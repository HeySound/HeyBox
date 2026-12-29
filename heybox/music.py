"""Read-only access to FN Music through 音桥's OpenSubsonic endpoint."""

from contextlib import suppress
import hashlib
import http.client
import json
import re
import secrets
import socket
import threading
import unicodedata
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urlencode

from . import network as outbound


class MusicError(RuntimeError):
    """Safe for a spoken error message. Never include upstream text."""


class MusicTimeout(MusicError):
    """Identify the timed-out operation without echoing the URL, title or account."""
    def __init__(self, method):
        stage = {"ping": "验证音乐会话", "search3": "搜索曲名", "getRandomSongs": "获取随机曲目",
                 "getStarred2": "读取收藏", "getPlaylists": "读取歌单列表",
                 "getPlaylist": "读取歌单", "stream": "读取歌曲音频"}.get(method, "访问音桥")
        super().__init__(stage + "超时")


class DownloadCancel:
    """One per turn or queued track, never shared between concurrent requests."""
    def __init__(self, turn=None):
        self._turn = turn
        self._lock = threading.RLock()
        self._cancelled = False
        self._socket = None

    def check(self):
        with self._lock:
            if self._cancelled or (self._turn is not None and self._turn.is_set()):
                raise MusicError("已取消读取歌曲")

    def attach(self, sock):
        with self._lock:
            self.check()
            # HTTPConnection may drop its socket on Connection: close while
            # HTTPResponse keeps reading. Own a duplicate, even for TLS, so
            # shutdown never races a closed/reused descriptor or SSL state.
            self._socket = socket.fromfd(sock.fileno(), sock.family, sock.type, sock.proto)

    def cancel(self):
        with self._lock:
            self._cancelled = True
            if self._socket is not None:
                with suppress(OSError):
                    self._socket.shutdown(socket.SHUT_RDWR)

    def release(self):
        with self._lock:
            if self._socket is not None:
                self._socket.close()
                self._socket = None


class CatalogReads:
    """A single retry budget shared by all metadata reads in one command or test."""

    def __init__(self, client, *, cancel=None, clock=monotonic, window=11):
        self.client = client
        self.cancel = cancel
        self.clock = clock
        self.started = clock()
        self.window = window
        self.retried = None

    def read(self, method, *args):
        # Do not retry session checks, transfers, authentication or audio output.
        if method not in ("random_songs", "search", "favorites", "playlist"):
            raise ValueError("非曲库查询")
        operation = getattr(self.client, method)
        options = {} if self.cancel is None else {"cancel": self.cancel}
        if self.cancel is not None:
            self.cancel.check()
        try:
            return operation(*args, **options)
        except MusicTimeout:
            if self.retried or self.clock() - self.started > self.window:
                raise
            if self.cancel is not None:
                self.cancel.check()
            self.retried = method
        return operation(*args, **options)


@dataclass(frozen=True)
class Track:
    id: str
    title: str
    artist: str


_AUDIO_LIMIT = 64 * 1024 * 1024
_JSON_LIMIT = 1024 * 1024
_BAD_RESPONSE = "音桥返回的数据格式异常"


def _key(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return "".join(c for c in value if c.isalnum())


def _response(body: bytes) -> dict:
    try:
        root = json.loads(body)["subsonic-response"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise MusicError(_BAD_RESPONSE) from None
    if not isinstance(root, dict):
        raise MusicError(_BAD_RESPONSE)
    if root.get("status") != "ok":
        error = root.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if code == 41:
            raise MusicError("请先在音桥绑定飞牛音乐账号")
        if code == 40:
            raise MusicError("请检查音桥账号和密码")
        raise MusicError("音桥请求失败，请检查曲库权限和服务状态")
    return root


def _items(body, group, key):
    result = _response(body).get(group)
    if not isinstance(result, dict) or not isinstance(result.get(key, []), list):
        raise MusicError(_BAD_RESPONSE)
    return result.get(key, [])


def _valid(value):
    return isinstance(value, str) and value.isprintable() and bool(value.strip())


def _tracks(items):
    tracks = []
    for item in items:
        if (isinstance(item, dict) and _valid(item.get("id")) and _valid(item.get("title"))
                and (item.get("artist") in ("", None) or _valid(item["artist"]))):
            tracks.append(Track(item["id"], item["title"], item.get("artist") or ""))
        if len(tracks) >= 100:
            break
    return tracks


class Music:
    def configured(self):
        return True  # The external client requires a non-empty login.

    def __init__(self, base_url: str, username: str, password: str, *, network: str = ""):
        self._network = outbound.validate(network)
        try:
            self._url = outbound.service_url(base_url)
        except ValueError:
            raise MusicError("音桥地址无效。HTTP 仅限本机或局域网，公网须用 HTTPS。请勿附带账号、参数或片段") from None
        if (not isinstance(username, str) or not username.strip()
                or not isinstance(password, str) or not password):
            raise MusicError("请先配置音桥账号和密码")
        self._prefix = self._url.path.rstrip("/")
        self._username, self._password = username.strip(), password

    def _post(self, method: str, *, cancel: DownloadCancel | None = None, **params) -> bytes:
        # OpenSubsonic token authentication. Send a fresh salt in the POST body.
        if cancel is not None:
            cancel.check()
        salt = secrets.token_hex(8)
        media = method == "stream"
        # http.client neither uses environment proxies nor follows redirects.
        try:
            target = outbound.target(self._url, self._network)
        except outbound.TargetError as error:
            raise MusicError(str(error)) from None
        transport = http.client.HTTPSConnection if self._url.scheme == "https" else http.client.HTTPConnection
        conn = None
        try:
            timeout = 30 if media else 8
            conn = transport(target.host, target.port, timeout=5 if cancel is not None else timeout,
                             source_address=target.source)
            if cancel is not None:
                # A cancelled DNS lookup or connection must not send credentials.
                cancel.check()
                conn.connect()
                conn.sock.settimeout(timeout)
                cancel.attach(conn.sock)
            token = hashlib.md5((self._password + salt).encode()).hexdigest()
            data = urlencode(dict(u=self._username, t=token, s=salt, v="1.16.1",
                                  c="HeyBox", f="json", **params))
            headers = {**target.headers, "Content-Type": "application/x-www-form-urlencoded"}
            conn.request("POST", f"{self._prefix}/rest/{method}.view", data, headers)
            with conn.getresponse() as response:
                if method == "ping" and response.status == 404:
                    raise MusicError("未找到音桥接口。请检查 OpenSubsonic 是否开启，地址末尾不要加 /rest")
                if response.status != 200:
                    raise MusicError("音桥请求失败，请检查服务地址或协议设置")
                mime = response.headers.get_content_type()
                is_audio = mime.startswith("audio/") or mime in (
                    "application/octet-stream", "application/ogg",
                )
                limit = _AUDIO_LIMIT if media and is_audio else _JSON_LIMIT
                expected = response.length
                if expected is not None and expected > limit:
                    raise MusicError("音桥返回的内容过大")
                body = response.read(limit + 1)
                if cancel is not None:
                    cancel.check()  # A shutdown can look like a successful read up to EOF.
                if len(body) > limit:
                    raise MusicError("音桥返回的内容过大")
                if not body or (expected is not None and len(body) != expected):
                    raise MusicError("音桥返回的内容不完整")
                if media and (not is_audio or body[:64].lstrip().startswith((b"{", b"<"))):
                    if mime == "application/json" or body[:64].lstrip().startswith(b"{"):
                        _response(body)  # Protocol errors can have HTTP status 200.
                    raise MusicError("音桥没有返回可播放的音频")
                return body
        except ConnectionRefusedError:
            if cancel is not None:
                cancel.check()
            if self._url.hostname in ("localhost", "localhost.", "127.0.0.1", "::1"):
                raise MusicError("NAS 本机端口拒绝连接。请确认已单独安装并启动「音桥」，再核对播放器端口") from None
            raise MusicError("音桥端口拒绝连接。请检查服务是否启动、地址和播放器端口是否正确") from None
        except TimeoutError:
            if cancel is not None:
                cancel.check()
            raise MusicTimeout(method) from None
        except (OSError, ValueError, http.client.HTTPException):
            if cancel is not None:
                cancel.check()
            raise MusicError("连接音桥失败，请检查服务和网络") from None
        finally:
            if cancel is not None:
                cancel.release()
            if conn is not None:
                conn.close()

    def ping(self) -> None:
        _response(self._post("ping"))

    def search(self, query: str, artist: str = "", *, cancel=None) -> list[Track]:
        query = query.strip()
        if query.startswith("《") and query.endswith("》"):
            query = query[1:-1].strip()
        if not _key(query):
            return []
        tracks = self._find(query, artist, cancel)
        # Prefer the literal title first. Many Chinese song titles contain 的.
        if not tracks and not artist:
            singer, _, title = query.partition("的")
            title = title.strip().strip("《》")
            if _key(singer) and _key(title):
                keyword = singer if title in ("歌", "音乐", "歌曲") else title
                tracks = self._find(keyword, singer, cancel)
        return tracks

    def _find(self, query: str, artist: str, cancel) -> list[Track]:
        body = self._post("search3", cancel=cancel, query=query, artistCount=0, albumCount=0, songCount=30)
        needle, singer = _key(query), _key(artist)
        tracks = []
        for track in _tracks(_items(body, "searchResult3", "song")):
            name, by = _key(track.title), _key(track.artist)
            if singer and singer not in by:
                continue
            if needle in name or needle in by:
                tracks.append(track)
        return sorted(tracks, key=lambda t: (
            _key(t.title) != needle, bool(singer) and _key(t.artist) != singer,
            needle not in _key(t.title),
        ))

    def random_songs(self, *, cancel=None) -> list[Track]:
        return _tracks(_items(self._post("getRandomSongs", size=30, cancel=cancel), "randomSongs", "song"))

    def favorites(self, *, cancel=None) -> list[Track]:
        return _tracks(_items(self._post("getStarred2", size=100, cancel=cancel), "starred2", "song"))

    def playlist(self, name: str, *, cancel=None) -> list[Track]:
        needle = _key(name)
        if not needle:
            return []
        lists = _items(self._post("getPlaylists", cancel=cancel), "playlists", "playlist")
        entries = [(item["id"], _key(item["name"])) for item in lists
                   if isinstance(item, dict) and _valid(item.get("name")) and _valid(item.get("id"))]
        matches = {key for key, title in entries if title == needle}
        # A local ASR may spell 轻音乐 as 情音乐. Never guess among homophones.
        if not matches and re.fullmatch(r"[一-龥]{2,16}", needle):
            from pypinyin import lazy_pinyin
            sounds = lazy_pinyin(needle)
            matches = {key for key, title in entries if len(title) == len(needle)
                       and re.fullmatch(r"[一-龥]+", title) and lazy_pinyin(title) == sounds}
        if len(matches) > 1:
            raise MusicError("有多个同名或同音歌单，请先在飞牛音乐里区分名称")
        if not matches:
            return []
        return _tracks(_items(self._post("getPlaylist", id=matches.pop(), cancel=cancel), "playlist", "entry"))

    def download(self, track: Track, *, cancel: DownloadCancel | None = None) -> bytes:
        return self._post("stream", id=track.id, cancel=cancel)
