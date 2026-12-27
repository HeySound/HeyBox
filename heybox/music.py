"""Read-only access to FN Music through 音桥's OpenSubsonic endpoint."""

import hashlib
import http.client
import ipaddress
import json
import secrets
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from . import network as outbound


class MusicError(RuntimeError):
    """Safe for a spoken error message. Never include upstream text."""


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


class Music:
    def __init__(self, base_url: str, username: str, password: str, *, network: str = ""):
        self._network = outbound.validate(network)
        try:
            if (not isinstance(base_url, str) or not base_url.isascii()
                    or any(ord(c) <= 32 or ord(c) == 127 or c in "?#\\" for c in base_url)):
                raise ValueError
            url = urlsplit(base_url)
            host, port = url.hostname, url.port
            if (not host or port == 0 or url.username is not None
                    or "%" in host or url.netloc.endswith(":")):
                raise ValueError
            self._connection = http.client.HTTPSConnection
            if url.scheme == "http":
                # Use a literal address for plaintext requests, never a DNS answer.
                addr = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
                if not addr.is_loopback:
                    raise ValueError
                host = str(addr)
                self._connection = http.client.HTTPConnection
            elif url.scheme != "https":
                raise ValueError
        except ValueError:
            raise MusicError("音桥地址须为本机 HTTP 或 HTTPS，不能包含账号或参数") from None
        if (not isinstance(username, str) or not username.strip()
                or not isinstance(password, str) or not password):
            raise MusicError("请先配置音桥账号和密码")
        self._host, self._port = host, port
        self._prefix = url.path.rstrip("/")
        self._username, self._password = username.strip(), password

    def _post(self, method: str, **params) -> bytes:
        # OpenSubsonic token authentication. Send a fresh salt in the POST body.
        salt = secrets.token_hex(8)
        media = method == "stream"
        # http.client neither uses environment proxies nor follows redirects.
        try:
            address = outbound.source(self._network, self._host)
        except OSError:
            raise MusicError("所选网卡暂无可用的 IPv4 地址") from None
        conn = None
        try:
            conn = self._connection(self._host, self._port, timeout=30 if media else 8,
                                    source_address=address)
            token = hashlib.md5((self._password + salt).encode()).hexdigest()
            data = urlencode(dict(u=self._username, t=token, s=salt, v="1.16.1",
                                  c="HeyBox", f="json", **params))
            conn.request("POST", f"{self._prefix}/rest/{method}.view", data,
                         {"Content-Type": "application/x-www-form-urlencoded"})
            with conn.getresponse() as response:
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
                if len(body) > limit:
                    raise MusicError("音桥返回的内容过大")
                if not body or (expected is not None and len(body) != expected):
                    raise MusicError("音桥返回的内容不完整")
                if media and (not is_audio or body[:64].lstrip().startswith((b"{", b"<"))):
                    if mime == "application/json" or body[:64].lstrip().startswith(b"{"):
                        _response(body)  # Protocol errors can have HTTP status 200.
                    raise MusicError("音桥没有返回可播放的音频")
                return body
        except TimeoutError:
            raise MusicError("音桥服务超时") from None
        except (OSError, ValueError, http.client.HTTPException):
            raise MusicError("连接音桥失败，请检查服务和网络") from None
        finally:
            if conn is not None:
                conn.close()

    def ping(self) -> None:
        _response(self._post("ping"))

    def search(self, query: str, artist: str = "") -> list[Track]:
        query = query.strip()
        if query.startswith("《") and query.endswith("》"):
            query = query[1:-1].strip()
        if not _key(query):
            return []
        tracks = self._find(query, artist)
        # Prefer the literal title first. Many Chinese song titles contain 的.
        if not tracks and not artist:
            singer, _, title = query.partition("的")
            title = title.strip().strip("《》")
            if _key(singer) and _key(title):
                keyword = singer if title in ("歌", "音乐", "歌曲") else title
                tracks = self._find(keyword, singer)
        return tracks

    def _find(self, query: str, artist: str) -> list[Track]:
        root = _response(self._post("search3", query=query, artistCount=0,
                                    albumCount=0, songCount=30))
        result = root.get("searchResult3")
        if not isinstance(result, dict) or not isinstance(result.get("song", []), list):
            raise MusicError(_BAD_RESPONSE)
        needle, singer = _key(query), _key(artist)
        tracks = []
        for item in result.get("song", []):
            if not isinstance(item, dict):
                continue
            fields = item.get("id"), item.get("title"), item.get("artist", "")
            if (not all(isinstance(field, str) and field.isprintable() for field in fields)
                    or not fields[0].strip() or not fields[1].strip()):
                continue
            track = Track(*fields)
            name, by = _key(track.title), _key(track.artist)
            if singer and singer not in by:
                continue
            if needle in name or needle in by:
                tracks.append(track)
        return sorted(tracks, key=lambda t: (
            _key(t.title) != needle, bool(singer) and _key(t.artist) != singer,
            needle not in _key(t.title),
        ))

    def download(self, track: Track) -> bytes:
        return self._post("stream", id=track.id)
