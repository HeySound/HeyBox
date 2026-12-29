"""Exercise the protocol on loopback with synthetic metadata and bytes only."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qsl

from heybox.music import DownloadCancel, Music, MusicError, Track


def reply(status="ok", **fields):
    data = {"subsonic-response": {"status": status, **fields}}
    return 200, "application/json; charset=utf-8", json.dumps(data).encode()


def songs(*items):
    return reply(searchResult3={"song": items})


class Bridge(BaseHTTPRequestHandler):
    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        fields = dict(parse_qsl(data.decode(), keep_blank_values=True))
        self.server.calls.append((self.path, self.headers.get_content_type(), fields))
        status, mime, body = self.server.replies.pop(0)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        if status == 307:
            self.send_header("Location", "/redirect")
        if self.server.declare_size:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class MusicTests(unittest.TestCase):
    def setUp(self):
        server = self.server = HTTPServer(("127.0.0.1", 0), Bridge)
        server.calls, server.replies, server.declare_size = [], [], True
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.music = Music(f"http://127.0.0.1:{server.server_port}/bridge/", "测试", "test-only")
        self.track = Track("id/A&9", "测试曲", "虚拟乐团")

    def test_legacy_panel_silent_check_in_real_child(self):
        from heybox import audio, server, settings
        old = dict(music_url=f"http://127.0.0.1:{self.server.server_port}/bridge",
                   music_username="fixture", music_password="test-only")
        row = vars(self.track)
        self.server.replies.extend([reply(), reply(randomSongs={"song": [row]}), songs(row),
                                    (200, "audio/wav", audio.wav(bytes(4*16000*2)))])
        with TemporaryDirectory() as root, patch.dict(os.environ, TRIM_PKGETC=root):
            settings.path().write_text(json.dumps(old))
            result = server.Worker().music_action("check", {})
            self.assertEqual(set(result.pop("timings_ms")), {"session", "list", "search", "download", "decode"})
            self.assertEqual(result, dict(found=True, searched=True, decoded=True, seconds=3, played=False))
            self.assertEqual(json.loads(settings.path().read_text()), old)
        self.assertEqual([call[0] for call in self.server.calls],
                         [f"/bridge/rest/{m}.view" for m in ("ping", "getRandomSongs", "search3", "stream")])

    def test_collections_use_read_only_endpoints_and_exact_list_name(self):
        row = vars(self.track)
        self.server.replies.extend([
            reply(randomSongs={"song": [None, row]}),
            reply(starred2={"song": [row] * 101}),
            reply(playlists={"playlist": [{"id": "A", "name": "测试一"}, {"id": "B", "name": "测试"}]}),
            reply(playlist={"entry": [row]}),
        ])
        self.assertEqual(self.music.random_songs(), [self.track])
        self.assertEqual(len(self.music.favorites()), 100)
        self.assertEqual(self.music.playlist("测 试"), [self.track])
        self.assertEqual(self.server.calls[-1][2]["id"], "B")
        self.assertEqual([call[0] for call in self.server.calls],
                         [f"/bridge/rest/{m}.view" for m in
                          ("getRandomSongs", "getStarred2", "getPlaylists", "getPlaylist")])

    def test_playlist_prefers_literal_name_then_unique_local_pronunciation(self):
        opts = [{"id": "A", "name": "轻音乐"}, {"id": "B", "name": "情音乐"}]
        entries = reply(playlist={"entry": [vars(self.track)]})
        self.server.replies.extend([
            reply(playlists={"playlist": opts}), entries,
            reply(playlists={"playlist": opts[:1]}), entries,
            reply(playlists={"playlist": opts}),
        ])
        self.assertEqual(self.music.playlist("情音乐"), [self.track])
        self.assertEqual(self.server.calls[-1][2]["id"], "B")
        self.assertEqual(self.music.playlist("情音乐"), [self.track])
        self.assertEqual(self.server.calls[-1][2]["id"], "A")
        with self.assertRaisesRegex(MusicError, "同音"):
            self.music.playlist("清音乐")
        self.assertEqual(len(self.server.calls), 5)

    def test_playlist_does_not_guess_or_trust_malformed_results(self):
        self.server.replies.extend([
            reply(playlists={"playlist": [{"id": "1", "name": "测试歌单"}]}),
            reply(playlists={"playlist": [{"id": "1", "name": "测试"}, {"id": "2", "name": "测试"}]}),
            reply(playlists={"playlist": "not a list"}),
        ])
        self.assertEqual(self.music.playlist("测试"), [])
        with self.assertRaisesRegex(MusicError, "同名"):
            self.music.playlist("测试")
        with self.assertRaisesRegex(MusicError, "格式"):
            self.music.playlist("测试")

    def test_ping_search_stream_post_with_fresh_credentials(self):
        self.server.replies.extend([
            reply(),
            songs(vars(self.track)),
            (200, "audio/mpeg", b"synthetic bytes"),
        ])
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            self.assertIsNone(self.music.ping())
            self.assertEqual(self.music.search("测试曲"), [self.track])
            self.assertEqual(self.music.download(self.track), b"synthetic bytes")
        self.assertEqual(len(self.server.calls), 3)
        salts = set()
        for method, (path, mime, form) in zip(("ping", "search3", "stream"), self.server.calls):
            self.assertEqual(path, f"/bridge/rest/{method}.view")
            self.assertEqual(mime, "application/x-www-form-urlencoded")
            self.assertEqual(form["u"], "测试")
            self.assertEqual(form["f"], "json")
            self.assertEqual(form["v"], "1.16.1")
            self.assertEqual(form["c"], "HeyBox")
            self.assertNotIn("p", form)
            self.assertNotIn("test-only", form.values())
            salt = form["s"]
            self.assertNotIn(salt, salts)
            salts.add(salt)
            self.assertEqual(form["t"], hashlib.md5(("test-only" + salt).encode()).hexdigest())
        self.assertEqual(self.server.calls[1][2]["query"], "测试曲")
        self.assertEqual(self.server.calls[2][2]["id"], self.track.id)

    def test_title_fallback_artist_filter_and_ranking(self):
        self.server.replies.extend([
            reply(searchResult3={}),
            songs(
                {"id": "1", "title": "测试曲", "artist": "其他"},
                {"id": "2", "title": "测试曲 Live", "artist": "虚拟乐团"},
                {"id": "3", "title": "完全无关", "artist": "虚拟乐团"},
                vars(self.track),
            ),
            songs(vars(self.track)),
        ])
        result = self.music.search("虚拟乐团的《测试曲》")
        self.assertEqual([t.id for t in result], ["id/A&9", "2"])
        self.assertEqual(self.server.calls[1][2]["query"], "测试曲")
        self.assertEqual(self.music.search("测试曲", "其他"), [])
        self.assertEqual(self.music.search("*"), [])
        self.assertEqual(len(self.server.calls), 3)

    def test_literal_title_precedes_split(self):
        literal = Track("l", "测试的歌", "小组")
        self.server.replies.append(songs(vars(literal)))
        self.assertEqual(self.music.search("测试的歌"), [literal])
        self.assertEqual(len(self.server.calls), 1)

    def test_refused_bridge_distinguishes_nas_from_remote_service(self):
        for host in ("127.0.0.1", "localhost", "[::1]", "192.168.1.20"):
            with self.subTest(host=host), patch.object(
                    http.client.HTTPConnection, "request", side_effect=ConnectionRefusedError("test-only")):
                client = Music(f"http://{host}:14040", "测试", "test-only")
                with self.assertRaisesRegex(MusicError, "端口拒绝连接") as error:
                    client.ping()
                message = str(error.exception)
                self.assertEqual("单独安装" in message, host != "192.168.1.20")
                self.assertNotIn(host, message)
                self.assertNotIn("test-only", message)

    def test_ping_protocol_error_is_distinct_from_account_and_track_errors(self):
        missing = (404, "text/plain", b"test-only")
        self.server.replies.extend([missing, reply("failed", error={"code": 41}),
                                    reply("failed", error={"code": 40}), missing])
        for hint in ("OpenSubsonic", "绑定", "密码"):
            with self.assertRaisesRegex(MusicError, hint) as error:
                self.music.ping()
            self.assertNotIn("test-only", str(error.exception))
        with self.assertRaises(MusicError) as error:
            self.music.download(self.track)
        self.assertNotIn("OpenSubsonic", str(error.exception))

    def test_protocol_errors_never_expose_remote_text(self):
        self.server.replies.extend([
            reply("failed", error={"code": 41, "message": "test-only"}),
            reply("failed", error={"code": 40, "message": "test-only"}),
            (200, "text/html", b"test-only"),
            (200, "application/json", b"test-only"),
            (403, "text/plain", b"test-only"),
            reply(searchResult3={"song": "test-only"}),
        ])
        for call in (self.music.ping, lambda: self.music.download(self.track),
                     lambda: self.music.download(self.track), self.music.ping,
                     self.music.ping, lambda: self.music.search("测试曲")):
            with self.assertRaises(MusicError) as error:
                call()
            self.assertNotIn("test-only", str(error.exception))

    def test_redirect_is_not_followed(self):
        self.server.replies.extend([(307, "text/plain", b"redirect"), reply()])
        with self.assertRaises(MusicError):
            self.music.ping()
        self.assertEqual(len(self.server.calls), 1)

    def test_mislabeled_error_body_is_not_played(self):
        for body in (b" <html>test-only</html>", reply("failed", error={"code": 41})[2]):
            self.server.replies.append((200, "application/octet-stream", body))
            with self.assertRaises(MusicError):
                self.music.download(self.track)

    def test_audio_limit_and_empty_body(self):
        for declare_size in (False, True):
            self.server.declare_size = declare_size
            for body in (b"", b"12345"):
                self.server.replies.append((200, "application/octet-stream", body))
                with patch("heybox.music._AUDIO_LIMIT", 4), self.assertRaises(MusicError):
                    self.music.download(self.track)

    def test_timeout_is_sanitized(self):
        with patch("http.client.HTTPConnection.request", side_effect=TimeoutError("test-only")):
            with self.assertRaises(MusicError) as error:
                self.music.ping()
            self.assertNotIn("test-only", str(error.exception))

    def test_cancel_wakes_header_and_body_reads_and_releases_worker(self):
        original_read = http.client.HTTPResponse.read

        def read(response, *args):
            # getresponse() has already dropped the HTTP/1.0 socket here.
            reading.set()
            return original_read(response, *args)

        def stall(handler):
            handler.rfile.read(int(handler.headers["Content-Length"]))
            if stage == "headers":
                reading.set()
            else:
                handler.send_response(200)
                handler.send_header("Content-Type", "audio/mpeg")
                if stage == "fixed":
                    handler.send_header("Content-Length", "100")
                handler.end_headers()
                handler.wfile.write(b"incomplete")
            handler.connection.settimeout(3)
            try:
                if not handler.connection.recv(1):
                    closed.set()
            except ConnectionResetError:
                closed.set()
            except TimeoutError:
                pass

        with ThreadPoolExecutor(max_workers=1) as pool:
            for stage in ("headers", "fixed", "until-eof"):
                with self.subTest(stage=stage):
                    token, reading, closed = DownloadCancel(), threading.Event(), threading.Event()
                    with patch.object(Bridge, "do_POST", stall), patch.object(http.client.HTTPResponse, "read", read):
                        future = pool.submit(self.music.download, self.track, cancel=token)
                        try:
                            self.assertTrue(reading.wait(2))
                        finally:
                            token.cancel()
                        with self.assertRaisesRegex(MusicError, "取消"):
                            future.result(timeout=1)
                        self.assertTrue(closed.wait(1))
                    token.cancel()  # Safe after the worker has closed its copy.
                    self.server.replies.append((200, "audio/mpeg", b"next"))
                    fresh = pool.submit(self.music.download, self.track, cancel=DownloadCancel())
                    self.assertEqual(fresh.result(timeout=2), b"next")

    def test_cancel_before_or_during_connect_never_posts_credentials(self):
        token = DownloadCancel()
        token.cancel()
        with patch("heybox.music.outbound.target") as target, self.assertRaisesRegex(MusicError, "取消"):
            self.music.download(self.track, cancel=token)
        target.assert_not_called()
        token = DownloadCancel()
        original_connect = http.client.HTTPConnection.connect

        def connect(conn):
            original_connect(conn)
            token.cancel()

        with patch.object(http.client.HTTPConnection, "connect", connect), self.assertRaisesRegex(MusicError, "取消"):
            self.music.download(self.track, cancel=token)
        self.assertEqual(self.server.calls, [])

    def test_url_boundaries(self):
        for url in ("http://nas.test", "http://192.169.1.2", "ftp://localhost",
                    "https://test-only@nas.test", "https://nas.test/?token=test-only",
                    "http://localhost:99999", "http://127.0.0.1#test-only",
                    "http://127.0.0.1:", "https://host.test/%20?", "http://127.0.0.1\t/"):
            with self.subTest(url=url), self.assertRaises(MusicError) as error:
                Music(url, "test", "test-only")
            self.assertNotIn("test-only", str(error.exception))
        for url in ("http://192.168.1.2", "http://[::1]:14040", "http://localhost", "https://nas.test"):
            Music(url, "test", "test-only")
