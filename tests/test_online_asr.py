"""Wire-level sherpa-onnx tests. The only real sockets listen on loopback."""
from contextlib import contextmanager
import json
import socket
import struct
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import patch

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

from heybox import network, online_asr, settings
from heybox.models import Endpoint, ModelError


PCM = bytes(640)


@contextmanager
def loopback(handler, **options):
    with serve(handler, "127.0.0.1", 0, close_timeout=0.2, **options) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.socket.getsockname()[1]
        finally:
            server.shutdown()
            worker.join(1)


def recognize(port, frames=(PCM,), **kwargs):
    endpoint = Endpoint(f"http://localhost:{port}/", "unused", "test-key")
    kwargs.setdefault("cancel", Event())
    return online_asr.transcribe(endpoint, frames, **kwargs)


class OnlineASRTest(unittest.TestCase):
    def test_frames_and_partials_interleave_with_original_host_and_path(self):
        first = Event()
        seen, received, updates = [], [], []
        samples = struct.pack("<4h", -32768, 0, 16384, 32767) + bytes(632)

        def server(ws):
            seen.append((ws.request.path, ws.request.headers["Host"], ws.request.headers["Authorization"]))
            received.append(ws.recv(timeout=2))
            ws.send('{"segment":0,"text":"暂"}')
            received.extend((ws.recv(timeout=2), ws.recv(timeout=2)))
            ws.send('{"segment":0,"text":"暂停","is_final":true}')
            ws.send('{"segment":1,"text":"音乐","is_final":true,"is_eof":true}')
            ws.send("Done!")

        def source():
            yield samples
            if not first.wait(2):
                raise TimeoutError("partial wasn't delivered while recording")
            yield PCM

        def partial(text):
            updates.append(text)
            first.set()

        with loopback(server) as port:
            config = dict(settings.DEFAULTS, duplex=True, local_asr=False, network="test0",
                          asr_url=f"ws://gpu.lan:{port}/stream/input", asr_key="test-key")
            models = settings.models(config)
            target = network.Target("127.0.0.1", port, ("127.0.0.1", 0), {"Host": f"gpu.lan:{port}"})
            with patch.object(network, "target", return_value=target) as resolve, \
                    patch.object(socket, "create_connection", wraps=socket.create_connection) as dial:
                result = models.transcribe_stream(source(), cancel=Event(), on_partial=partial)
            self.assertEqual(resolve.call_args.args[1], "test0")
            self.assertEqual(dial.call_args.args[0], ("127.0.0.1", port))
            self.assertEqual(dial.call_args.kwargs["source_address"], target.source)
            self.assertEqual(seen, [("/stream/input", f"gpu.lan:{port}", "Bearer test-key")])
        self.assertEqual(result, "暂停音乐")
        self.assertEqual(updates, ["暂", "暂停", "暂停音乐"])
        self.assertEqual(received, [struct.pack("<4f", -1, 0, .5, 32767 / 32768) + bytes(1264),
                                    bytes(1280), "Done"])

    def test_python_server_finishes_with_json_and_normal_close(self):
        def server(ws):
            _receive_until_done(ws)
            for text in ["播放", "播放", "播放测试歌曲"]:
                ws.send(json.dumps({"text": text, "segment": 0}))
            ws.send('{"text":"","segment":1}')  # Endpoint reset before padding silence.

        updates = []
        with loopback(server) as port:
            self.assertEqual(recognize(port, on_partial=updates.append), "播放测试歌曲")
        self.assertEqual(updates, ["播放", "播放测试歌曲"])

    def test_invalid_results_never_become_commands_or_diagnostics(self):
        for message in ("private-marker", b"private-marker", '{"text":2}', '{"error":"private-marker"}',
                        '{"text":"private-marker","segment":-1}', '{"text":" "}', "X" * 65537):
            def server(ws):
                _receive_until_done(ws)
                ws.send(message)

            with self.subTest(kind=type(message), length=len(message)), loopback(server) as port:
                with self.assertRaises(ModelError) as failure:
                    recognize(port)
                self.assertNotIn("test-key", str(failure.exception))
                self.assertNotIn("private-marker", str(failure.exception))

    def test_incomplete_or_abnormal_close_discards_partial(self):
        for code in (1000, 1001, 1011):
            def server(ws):
                _receive_until_done(ws)
                ws.send('{"text":"停止播放","is_eof":false}')
                ws.close(code, "private-marker")

            with self.subTest(code=code), loopback(server) as port:
                with self.assertRaises(ModelError) as failure:
                    recognize(port)
                self.assertNotIn("private-marker", str(failure.exception))

    def test_redirect_is_rejected_without_reconnecting(self):
        paths = []

        def redirect(connection, request):
            paths.append(request.path)
            response = connection.respond(302, "private-marker")
            response.headers["Location"] = f"ws://127.0.0.1:{port}/redirect"
            return response

        with loopback(lambda ws: None, process_request=redirect) as port:
            with self.assertRaises(ModelError) as failure:
                recognize(port)
        self.assertEqual(paths, ["/"])
        self.assertNotIn("private-marker", str(failure.exception))

    def test_wss_keeps_certificate_hostname_and_disables_proxies_and_debug_traces(self):
        endpoint = Endpoint("https://example.invalid/speech", "unused")
        target = network.Target("127.0.0.1", 443, None, {})
        with patch.object(network, "target", return_value=target), patch.object(socket, "create_connection"), \
                patch.object(online_asr, "connect", side_effect=OSError("secret")) as connect:
            with self.assertRaises(ModelError):
                online_asr.transcribe(endpoint, [PCM], cancel=Event())
        self.assertEqual(connect.call_args.args[0], "wss://example.invalid/speech")
        opts = connect.call_args.kwargs
        self.assertIsNone(opts["proxy"])
        self.assertNotIn("ssl", opts)
        self.assertNotIn("server_hostname", opts)
        self.assertTrue(opts["logger"].disabled)
        self.assertEqual(opts["additional_headers"], {})

    def test_cancel_interrupts_receive_and_shuts_down_the_peer(self):
        cancel, disconnected = Event(), Event()

        def server(ws):
            _receive_until_done(ws)
            cancel.set()
            try:
                ws.recv(timeout=2)
            except ConnectionClosed:
                disconnected.set()

        with loopback(server) as port:
            self.assertEqual(recognize(port, cancel=cancel), "")
            self.assertTrue(disconnected.wait(1))

    def test_cancel_before_and_during_dns_never_sends_audio(self):
        cancelled, release = Event(), Event()
        cancelled.set()
        with patch.object(network, "target") as target:
            self.assertEqual(recognize(12345, cancel=cancelled), "")
            target.assert_not_called()
        cancelled.clear()

        def lookup(*args):
            cancelled.set()
            release.wait(2)
            return network.Target("127.0.0.1", 12345, None, {})

        with patch.object(network, "target", side_effect=lookup), patch.object(socket, "create_connection") as dial:
            start = monotonic()
            try:
                self.assertEqual(recognize(12345, cancel=cancelled), "")
                self.assertLess(monotonic() - start, 1)
            finally:
                release.set()
            dial.assert_not_called()

    def test_deadline_audio_limit_and_malformed_pcm(self):
        def server(ws):
            try:
                while ws.recv(timeout=2):
                    pass
            except ConnectionClosed:
                pass

        with loopback(server) as port, patch.object(online_asr, "_TIMEOUT", 0.15):
            for frames in ([], [b"x"], [bytes(online_asr._MAX_PCM + 2)], [PCM]):
                with self.subTest(count=len(frames)), self.assertRaises(ModelError):
                    recognize(port, frames)


def _receive_until_done(ws):
    while ws.recv(timeout=2) != "Done":
        pass
