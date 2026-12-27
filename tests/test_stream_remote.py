"""Exercise HTTP framing against a loopback-only stub, with no audio devices or model."""
from contextlib import suppress
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
import wave

from heybox import stream_remote
from heybox import network
from heybox.models import Endpoint, ModelError, Models

SSE = "text/event-stream; charset=utf-8"
DONE = b"data: [DONE]\n\n"


def event(data):
    return b"data: " + json.dumps(data, ensure_ascii=False).encode() + b"\r\n\r\n"


def delta(text, **extra):
    return event({"choices": [{"index": 0, "delta": {"content": text, **extra}}]})


def unpack(data):
    with wave.open(io.BytesIO(data), "rb") as wav:
        return wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.readframes(wav.getnframes())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, self.headers, body))
        with suppress(OSError):
            self.server.respond(self)

    def begin(self, mime, *, status=200, length=None, chunked=False):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Connection", "close")
        if status == 307:
            self.send_header("Location", "/other")
        if length is not None:
            self.send_header("Content-Length", str(length))
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()


class StreamTest(unittest.TestCase):
    def setUp(self):
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.server = server
        self.server.calls = []
        self.token = Event()
        endpoint = Endpoint(f"http://127.0.0.1:{server.server_port}/v1/", "fixture", "stub",
                            network="missing")
        self.client = Models(endpoint, endpoint, endpoint, "mock", stream_chat=True,
                             stream_tts=True, stream_asr=True)
        self.addCleanup(self.client.reset)

    def answer(self, body, mime=SSE, status=200, length=None):
        def respond(conn):
            conn.begin(mime, status=status, length=length)
            conn.wfile.write(body)
        self.server.respond = respond

    def chat(self, text="小猫叫什么"):
        return "".join(self.client.reply_stream(text, cancel=self.token))

    def test_sse_fragmented_utf8_reasoning_and_history(self):
        chunks = (b": keep-alive\r\n\r\n" + delta(None, role="assistant", reasoning_content="private")
                  + delta("<thi") + delta("nk>private<ANAL") + delta("YSIS>hidden</analysis>")
                  + delta("</th") + delta("ink>栗子。") + delta("<reasoning>secret</reasoning>可爱。")
                  + event({"choices": [{"delta": {}, "finish_reason": "stop"}]})
                  + event({"choices": [], "usage": {}}) + DONE)

        def respond(conn):
            conn.begin(SSE, chunked=True)
            for i in range(0, len(chunks), 5):
                block = chunks[i:i + 5]
                conn.wfile.write(b"%x\r\n%s\r\n" % (len(block), block))
            conn.wfile.write(b"0\r\n\r\n")

        self.server.respond = respond
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            self.assertEqual(self.chat(), "栗子。可爱。")
            self.assertEqual(self.chat("再说一次"), "栗子。可爱。")
        path, headers, body = self.server.calls[-1]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer stub")
        self.assertEqual(headers["Accept"], "text/event-stream")
        request = json.loads(body)
        self.assertIs(request["stream"], True)
        self.assertEqual(request["messages"][-2], {"role": "assistant", "content": "栗子。可爱。"})

    def test_answer_begins_before_done_and_late_interrupt_drops_history(self):
        release = Event()

        def respond(conn):
            conn.begin(SSE)
            conn.wfile.write(delta("第一句。"))
            if release.wait(2):
                conn.wfile.write(delta("第二句。") + DONE)

        self.server.respond = respond
        chunks = self.client.reply_stream("测试", cancel=self.token)
        self.assertEqual(next(chunks), "第一句。")
        release.set()
        self.assertEqual("".join(chunks), "第二句。")
        self.token.set()  # TTS is still playing this answer when the user interrupts.
        self.token = Event()
        self.chat("新问题")
        self.assertEqual(len(json.loads(self.server.calls[-1][2])["messages"]), 2)

    def test_no_hidden_or_partial_turn_is_committed(self):
        for body in [delta("<think>secret") + DONE, delta("secret") + delta("</think>") + DONE,
                     delta("有第一句。"), b"data: invalid\n\n", delta("", tool_calls=[{}]) + DONE,
                     delta("secret", role="system") + DONE,
                     event({"choices": [{"delta": {}, "finish_reason": "stop"}]}) + delta("secret") + DONE,
                     event({"error": "secret"}) + DONE, b"data: " + b"x" * 65536 + b"\n\n"]:
            self.answer(body)
            with self.assertRaises(ModelError) as error:
                self.chat()
            self.assertNotIn("secret", str(error.exception))
            self.assertFalse(self.client._history)

    def test_reset_invalidates_pending_commit(self):
        self.answer(delta("第一句。") + delta("第二句。") + DONE)
        chunks = self.client.reply_stream("测试", cancel=self.token)
        self.assertEqual(next(chunks), "第一句。")
        self.client.reset()
        list(chunks)
        self.assertFalse(self.client._history)

    def test_comparison_survives_an_unpaired_angle_bracket(self):
        self.answer(delta("比较数字。1 <") + delta(" 2。") + DONE)
        self.assertEqual(self.chat(), "比较数字。1 < 2。")

    def test_cancel_interrupts_blocked_socket_before_headers(self):
        waiting, disconnected = Event(), Event()

        def respond(conn):
            waiting.set()
            conn.connection.settimeout(2)
            if not conn.connection.recv(1):
                disconnected.set()

        self.server.respond = respond
        replies = []
        worker = Thread(target=lambda: replies.append(self.chat()), daemon=True)
        worker.start()
        self.assertTrue(waiting.wait(2))
        self.token.set()
        worker.join(1)
        self.assertEqual(replies, [""])
        self.assertTrue(disconnected.wait(1))
        self.assertFalse(self.client._history)

    def test_cancel_closes_response_when_consumer_is_paused(self):
        disconnected = Event()

        def respond(conn):
            conn.begin(SSE)
            conn.wfile.write(delta("先回答。"))
            conn.connection.settimeout(2)
            if not conn.connection.recv(1):
                disconnected.set()

        self.server.respond = respond
        chunks = self.client.reply_stream("测试", cancel=self.token)
        self.assertEqual(next(chunks), "先回答。")
        self.token.set()
        self.assertTrue(disconnected.wait(1))
        self.assertEqual(list(chunks), [])
        self.assertFalse(self.client._history)

    def test_cancel_during_resolution_never_sends_a_stale_request(self):
        waiting, complete = Event(), Event()
        original = network.target

        def resolve(url, name):
            waiting.set()
            complete.wait(2)
            return original(url, name)

        answers = []
        with patch.object(network, "target", side_effect=resolve):
            worker = Thread(target=lambda: answers.append(self.chat()), daemon=True)
            worker.start()
            self.assertTrue(waiting.wait(2))
            self.token.set()
            worker.join(1)
            complete.set()
            self.assertEqual(answers, [""])
        self.assertFalse(self.client._history)
        self.assertFalse(self.server.calls)

    def test_streaming_enforces_lan_and_network_restrictions_before_connect(self):
        self.client.chat = Endpoint("http://gpu.local/v1", "model", "stub")
        with patch("socket.getaddrinfo", return_value=[(0, 1, 0, "", ("203.0.113.1", 80))]), \
                patch("heybox.models.HTTPConnection") as connect:
            with self.assertRaisesRegex(ModelError, "私网"):
                self.chat()
            connect.assert_not_called()
        self.client.chat = Endpoint("https://model.invalid/v1", "model", "stub", network="detached")
        with patch.object(network, "interfaces", return_value={}), \
                patch("heybox.models.HTTPSConnection") as connect:
            with self.assertRaisesRegex(ModelError, "网卡"):
                self.chat()
            connect.assert_not_called()

    def test_timeout_and_no_redirect_or_fallback(self):
        def respond(conn):
            conn.begin(SSE)
            time.sleep(0.4)

        self.server.respond = respond
        with patch.object(stream_remote, "_TIMEOUT", 0.12), self.assertRaisesRegex(ModelError, "超时"):
            self.chat()
        self.answer(b"secret", status=307)
        with self.assertRaisesRegex(ModelError, "HTTP 307"):
            self.chat()
        self.answer(b"secret", "application/json")
        with self.assertRaisesRegex(ModelError, "SSE"):
            self.chat()
        self.assertEqual(len(self.server.calls), 3)
        self.assertFalse(self.client._history)

    def test_external_asr_accumulated_partial_and_authoritative_final(self):
        self.answer(event({"type": "transcript.text.delta", "delta": "你"})
                    + event({"type": "transcript.text.delta", "delta": "好"})
                    + event({"type": "transcript.text.done", "text": "你好。"}))
        partial = []
        data = [bytes(640), bytes(640)]
        self.assertEqual(self.client.transcribe_stream(data, cancel=self.token,
                                                       on_partial=partial.append), "你好。")
        self.assertEqual(partial, ["你", "你好"])
        path, headers, body = self.server.calls[0]
        self.assertEqual(path, "/v1/audio/transcriptions")
        message = BytesParser().parsebytes(
            f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body)
        model, stream, file = message.get_payload()
        self.assertEqual(stream.get_param("name", header="Content-Disposition"), "stream")
        self.assertEqual(stream.get_payload(), "true")
        self.assertEqual(unpack(file.get_payload(decode=True)), (16000, 1, 2, bytes(1280)))
        self.answer(event({"type": "transcript.text.delta", "delta": "打开"}) + DONE)
        with self.assertRaises(ModelError):
            self.client.transcribe_stream(data, cancel=self.token)

    def test_external_pcm_first_block_plays_before_response_end(self):
        release = Event()

        def respond(conn):
            conn.begin("application/octet-stream")
            conn.wfile.write(bytes(9601))
            if release.wait(2):
                conn.wfile.write(bytes(5))

        self.server.respond = respond
        chunks = self.client.speak_stream("你好", cancel=self.token)
        first = next(chunks)
        self.assertEqual(unpack(first), (24000, 1, 2, bytes(9600)))
        release.set()
        tail, = chunks
        self.assertEqual(unpack(tail), (24000, 1, 2, bytes(6)))
        path, headers, data = self.server.calls[0]
        self.assertEqual(path, "/v1/audio/speech")
        self.assertEqual(json.loads(data)["response_format"], "pcm")

    def test_cancel_stops_transcription_before_final_and_audio_after_first_block(self):
        asr_closed, tts_closed = Event(), Event()

        def respond(conn):
            asr = conn.path.endswith("/transcriptions")
            conn.begin(SSE if asr else "audio/pcm")
            data = event({"type": "transcript.text.delta", "delta": "播放"}) if asr else bytes(9600)
            conn.wfile.write(data)
            conn.connection.settimeout(2)
            if not conn.connection.recv(1):
                (asr_closed if asr else tts_closed).set()

        self.server.respond = respond
        self.assertEqual(self.client.transcribe_stream([bytes(640)], cancel=self.token,
                                                       on_partial=lambda _: self.token.set()), "")
        self.assertTrue(asr_closed.wait(1))
        self.token = Event()
        chunks = self.client.speak_stream("测试", cancel=self.token)
        self.assertEqual(unpack(next(chunks))[-1], bytes(9600))
        self.token.set()
        self.assertTrue(tts_closed.wait(1))
        self.assertEqual(list(chunks), [])

    def test_invalid_pcm_is_not_rendered(self):
        for data, mime, length in [(b"RIFFxxxxWAVE", "audio/pcm", None),
                                   (bytes(640), "audio/pcm; rate=16000", None),
                                   (bytes(640), "audio/pcm; channels=2", None),
                                   (bytes(9601), "audio/pcm", 9601),
                                   (b"12345", "audio/pcm", None),
                                   (b'{"error":"secret"}', "application/json", None),
                                   (bytes(20), "audio/pcm", 24),
                                   (b"", "audio/pcm", (16 << 20) + 1)]:
            self.answer(data, mime, length=length)
            with self.assertRaises(ModelError):
                next(self.client.speak_stream("测试", cancel=self.token))

    def test_defaults_and_initial_cancel(self):
        self.client.stream_asr = self.client.stream_chat = self.client.stream_tts = False
        self.answer(b'{"text":"hello"}', "application/json")
        self.assertEqual(self.client.transcribe_stream([bytes(640)], cancel=self.token), "hello")
        self.assertNotIn(b'name="stream"', self.server.calls[-1][2])
        self.answer(b'{"choices":[{"message":{"content":"answer"}}]}', "application/json")
        self.assertEqual(self.chat(), "answer")
        self.assertNotIn("stream", json.loads(self.server.calls[-1][2]))
        self.answer(stream_remote._wav(bytes(320), 24000), "audio/wav")
        packet, = self.client.speak_stream("你好", cancel=self.token)
        self.assertEqual(unpack(packet)[0], 24000)
        self.assertEqual(json.loads(self.server.calls[-1][2])["response_format"], "wav")
        self.token.set()
        self.assertEqual(self.client.transcribe_stream([bytes(640)], cancel=self.token), "")
        self.assertEqual(self.chat(), "")
        self.assertEqual(list(self.client.speak_stream("你好", cancel=self.token)), [])
        self.assertEqual(len(self.server.calls), 3)
