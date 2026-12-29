"""Python ↔ Go helper regression. Run from the repository with Go and OpenSSL.

All identities, TLS certificates, files and endpoints are local test fixtures.
No system socket or hardware is used. The production CLI handles management.
"""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import shutil
from socketserver import UnixStreamServer
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote_plus, urlsplit
import wave

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from heybox import builtin_music as bridge
from heybox.music import MusicError, Track

USER, PASSWORD, CODE, TOKEN = "fixture-user", "fixture-password", "fixture-code", "fixture-session+/="
LOGIN = "/music/api/v1/user/password-login"
INIT = "/music/api/v1/initialization/state"
VERIFY = "/access_code_verify"


def silence():
    data = io.BytesIO()
    with wave.open(data, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(3200))
    return data.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, valid, payload, status=200):
        self.server.events.append((urlsplit(self.path).path, valid))
        binary = isinstance(payload, bytes)
        body = payload if binary else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "audio/wav" if binary else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Gateway(Handler):
    def headers_valid(self):
        code = base64.b64encode(CODE.encode()).decode()
        return (self.headers.get("X-Access-Code") == code and self.headers.get("X-Access-Source") == "app"
                and "Authorization" not in self.headers and "Cookie" not in self.headers)

    def do_GET(self):
        valid = self.headers_valid() and self.path in (INIT, VERIFY)
        self.respond(valid, {"code": 0, "data": {"initialized": True}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        valid = (self.headers_valid() and self.path == LOGIN and bool(self.headers.get("authx"))
                 and body.get("username") == USER and body.get("deviceId")
                 and body.get("password") == hashlib.sha256(PASSWORD.encode()).hexdigest()
                 and len(body) == 3)
        self.respond(bool(valid), {"code": 0, "data": {"userToken": TOKEN}})


class Socket(Handler):
    def do_GET(self):
        target = urlsplit(self.path)
        valid = (self.headers.get("Cookie") == "music-token=" + quote_plus(TOKEN)
                 and bool(self.headers.get("authx")) and "X-Access-Code" not in self.headers
                 and self.headers.get("X-Music-API") == "v1")
        path, query = target.path, parse_qs(target.query)
        if self.server.expired:
            self.respond(valid, {"code": 401, "msg": "private fixture"}, 401)
        elif path == "/music/api/v1/track/stream":
            self.respond(valid and query == {"guid": ["test-id"]}, silence())
        elif path == "/music/api/v1/playlist/list":
            self.respond(valid, {"code": 0, "data": [{"guid": "set", "name": "示例"}]})
        else:
            if path == "/music/api/v1/search/track":
                valid = valid and query.get("q") == ["测试曲"]
            if path == "/music/api/v1/track/playlist-detail/list":
                valid = valid and query.get("playlistGUID") == ["set"]
            song = {"guid": "test-id", "title": "测试曲", "artists": [{"name": "虚拟乐团"}]}
            self.respond(valid, {"code": 0, "data": {"list": [song]}})


@unittest.skipUnless(shutil.which("go") and shutil.which("openssl"), "requires Go and OpenSSL")
class BuiltinCLITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        files = Path(cls.enterClassContext(TemporaryDirectory(prefix="hb-cli-", dir="/tmp")))
        cls.program, cls.reader = files / "heybox-music", files / "reader"
        source = ROOT / "bridge"
        env = dict(os.environ, GOTOOLCHAIN="local", GOWORK="off", GOPROXY="off", GOTELEMETRY="off",
                   CGO_ENABLED="0", OPENSSL_CONF=os.devnull)

        def command(*args, data=None):
            return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  check=True, cwd=source, env=env, timeout=120).stdout

        command("go", "build", "-buildvcs=false", "-o", cls.program, "./cmd/heybox-music")
        # Production deliberately has no socket override. Add only a test entry
        # point via a Go overlay, never changing a source file or the constant.
        loader = files / "reader_test.go"
        loader.write_text('''package main
import ("os"; "path/filepath"; "testing")
func TestMain(m *testing.M) {
    dir := os.Getenv("TRIM_PKGETC")
    os.Exit(execute(os.Stdin, os.Stdout, dir, filepath.Join(dir, "fixture.sock")))
}
''')
        overlay = files / "overlay.json"
        destination = source / "cmd/heybox-music/reader_test.go"
        overlay.write_text(json.dumps({"Replace": {str(destination): str(loader)}}))
        command("go", "test", "-c", "-buildvcs=false", "-overlay", overlay, "-o", cls.reader,
                "./cmd/heybox-music")
        cert, key = files / "fixture.pem", files / "fixture.key"
        command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=fixture.invalid", "-keyout", key, "-out", cert)
        pub = command("openssl", "x509", "-in", cert, "-noout", "-pubkey")
        cls.pin = hashlib.sha256(command("openssl", "pkey", "-pubin", "-outform", "DER", data=pub)).hexdigest()
        cls.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.tls.load_cert_chain(cert, key)

    def start(self, server, *, tls=False):
        self.enterContext(server)
        if tls:
            server.socket = self.tls.wrap_socket(server.socket, server_side=True)
        server.events = []
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="hb-cfg-", dir="/tmp")))
        self.enterContext(patch.dict(os.environ, TRIM_PKGETC=str(self.root)))
        self.enterContext(patch.object(bridge, "HELPER", self.program))

    def test_unbound_and_pipe_errors(self):
        self.assertEqual(bridge.manage("status", {}), {"bound": False})
        with self.assertRaisesRegex(MusicError, "先绑定"):
            bridge.BuiltinMusic().ping()
        for raw in [b'{"op":"ping"}', b'{"op":"status"}{}', b'{"op":"not-supported"}', b"x" * 32769]:
            proc = subprocess.run([self.program], input=raw, capture_output=True, timeout=5,
                                  env={"TRIM_PKGETC": str(self.root)})
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(proc.stderr)
            self.assertEqual(list(json.loads(proc.stdout)), ["error"])
        self.assertEqual(bridge.manage("unbind", {}), {"bound": False})

    def test_binding_and_private_music_socket(self):
        http = self.start(HTTPServer(("127.0.0.1", 0), Gateway), tls=True)
        params = {"port": str(http.server_port)}
        self.assertEqual(bridge.manage("certificate", params), {"spki": self.pin})
        params.update(spki="0" * 64, username=USER, password=PASSWORD, accessCode=CODE)
        with self.assertRaisesRegex(MusicError, "指纹"):
            bridge.manage("bind", params)
        self.assertFalse(http.events)
        params["spki"] = self.pin
        self.assertEqual(bridge.manage("bind", params), {"bound": True})
        self.assertEqual(bridge.manage("status", {}), {"bound": True})
        client = bridge.BuiltinMusic()
        self.assertTrue(client.configured())
        server = self.start(UnixStreamServer(str(self.root / "fixture.sock"), Socket))
        server.expired = False
        with patch.object(bridge, "HELPER", self.reader):
            self.assertIsNone(client.ping())
            tracks = [Track("test-id", "测试曲", "虚拟乐团")]
            self.assertEqual(client.search("测试曲", "虚拟乐团"), tracks)
            self.assertEqual(client.random_songs(), tracks)
            self.assertEqual(client.favorites(), tracks)
            self.assertEqual(client.playlist("示例"), tracks)
            self.assertTrue(client.download(tracks[0]) == silence())
            server.expired = True
            with self.assertRaisesRegex(MusicError, "重新绑定"):
                client.ping()
        routes = ["user/me", "search/track", "track/list", "favorite-track/list", "playlist/list",
                  "track/playlist-detail/list", "track/stream", "user/me"]
        self.assertEqual(server.events, [("/music/api/v1/" + route, True) for route in routes])
        self.assertEqual(bridge.manage("unbind", {}), {"bound": False})
        self.assertFalse(client.configured())
        self.assertEqual(bridge.manage("status", {}), {"bound": False})
        self.assertEqual(http.events, [(path, True) for path in (VERIFY, INIT, LOGIN)])

    def test_builtin_diagnostics_and_harness_share_the_same_library(self):
        from heybox import audio, music_check, settings
        from heybox.harness import SpeakerHarness
        from unittest.mock import Mock

        http = self.start(HTTPServer(("127.0.0.1", 0), Gateway), tls=True)
        bridge.manage("bind", dict(port=str(http.server_port), spki=self.pin,
                                   username=USER, password=PASSWORD, accessCode=CODE))
        server = self.start(UnixStreamServer(str(self.root / "fixture.sock"), Socket))
        server.expired = False
        config = settings.load()
        self.assertEqual(config["music_mode"], "builtin")
        with patch.object(bridge, "HELPER", self.reader), patch.object(audio.ma, "PlaybackDevice") as out, \
                patch.object(audio.ma, "CaptureDevice") as mic:
            report = music_check.check(config)
            self.assertEqual(set(report.pop("timings_ms")), {"session", "list", "search", "download", "decode"})
            self.assertEqual(report, dict(found=True, searched=True, decoded=True, seconds=0.1, played=False))
            player, models = audio.Player(35), Mock()
            controls = SpeakerHarness(config, models, player, lambda *_: None)
            for query in ("播放测试曲", "播放我的收藏", "播放歌单示例", "随便放点音乐"):
                controls.handle(query)
                self.assertEqual(controls.tracks[0].id, "test-id")
                self.assertIsNotNone(player.song)
                controls.handle("暂停音乐")
                self.assertTrue(player.paused)
                controls.handle("继续播放")
                self.assertFalse(player.paused)
                controls.handle("停止播放")
                self.assertIsNone(player.song)
            controls.handle("把音乐调到百分之三十")
            self.assertEqual(player.music_level(), "30%")
            models.reply.assert_not_called()
            out.assert_not_called()
            mic.assert_not_called()
        self.assertTrue(all(valid for _, valid in server.events))


if __name__ == "__main__":
    unittest.main()
