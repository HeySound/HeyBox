"""Protocol tests use an in-process loopback server and synthetic silence."""

from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
import threading
import unittest
from unittest.mock import patch
import wave

from heybox.models import Endpoint, ModelError, Models


def silence():
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(320))
    return data.getvalue()


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, self.headers, body))
        status, data = self.server.result
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        if status == 307:
            self.send_header("Location", "/unexpected")
        self.end_headers()
        self.wfile.write(data)


class ModelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Provider)
        cls.address = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, args=(0.01,), daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self):
        self.server.calls = []
        self.server.result = (200, b'{"choices":[{"message":{"content":"answer"}}]}')
        self.models = Models(Endpoint(self.address + "/asr/v1/", "local/recognizer", "stub-a"),
                             Endpoint(self.address + "/chat/v1", "local/llm"),
                             Endpoint(self.address + "/tts/v1", "local/tts", "stub-b"), "vivian")

    def test_transcribe(self):
        self.server.result = (200, json.dumps({"text": " 你好世界 "}).encode())
        wav = silence()
        self.assertEqual(self.models.transcribe(wav), "你好世界")
        route, headers, body = self.server.calls[0]
        self.assertEqual(route, "/asr/v1/audio/transcriptions")
        self.assertEqual(headers["Authorization"], "Bearer stub-a")
        message = BytesParser().parsebytes(
            f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body
        )
        model, file = message.get_payload()
        self.assertEqual(model.get_param("name", header="Content-Disposition"), "model")
        self.assertEqual(model.get_payload(), "local/recognizer")
        self.assertEqual(file.get_param("name", header="Content-Disposition"), "file")
        self.assertEqual(file.get_filename(), "audio.wav")
        self.assertEqual(file.get_content_type(), "audio/wav")
        self.assertEqual(file.get_payload(decode=True), wav)

    def test_speak(self):
        self.server.result = (200, silence())
        self.assertEqual(self.models.speak("你好"), silence())
        route, headers, body = self.server.calls[0]
        self.assertEqual(route, "/tts/v1/audio/speech")
        self.assertEqual(headers["Authorization"], "Bearer stub-b")
        self.assertEqual(json.loads(body), {"voice": "vivian", "input": "你好",
                                           "model": "local/tts", "response_format": "wav"})

    @patch("heybox.models.Timer")
    def test_chat_history_limits_and_proxy_bypass(self, timer):
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}), \
                patch("heybox.models.monotonic", return_value=0) as clock:
            for i in range(6):
                clock.return_value = i
                self.assertEqual(self.models.reply(str(i)), "answer")
            route, headers, body = self.server.calls[-1]
            self.assertEqual(route, "/chat/v1/chat/completions")
            self.assertIsNone(headers.get("Authorization"))
            self.assertEqual(json.loads(body)["model"], "local/llm")
            messages = json.loads(body)["messages"]
            self.assertEqual(messages[0]["role"], "system")
            self.assertEqual([m["content"] for m in messages[1:]],
                             ["1", "answer", "2", "answer", "3", "answer", "4", "answer", "5"])
            clock.return_value = 304
            self.models.reply("follow-up")
            messages = json.loads(self.server.calls[-1][2])["messages"]
            self.assertEqual([m["content"] for m in messages[1:]], ["5", "answer", "follow-up"])
            timer.assert_called_once_with(300, self.models._expire)
            timer.return_value.start.assert_called_once()
            clock.return_value = 604
            timer.call_args.args[1]()
            self.assertFalse(self.models._history)

    @patch("heybox.models.Timer")
    def test_hidden_spans_never_enter_the_next_request(self, timer):
        reply = "<THINK>hidden<analysis>nested</analysis></THINK>\n **栗子**。"
        self.server.result = (200, json.dumps({"choices": [{"message": {"content": reply}}]}).encode())
        self.assertEqual(self.models.reply("取个名字"), "**栗子**。")
        self.models.reply("叫什么名字")
        messages = json.loads(self.server.calls[-1][2])["messages"]
        self.assertEqual(messages[-2], {"role": "assistant", "content": "**栗子**。"})

    def test_hidden_only_reply_is_not_remembered(self):
        for text in ["<think>hidden</think>", "hidden</think>", "<reasoning>hidden"]:
            with self.subTest(text=text):
                self.server.result = (200, json.dumps({"choices": [{"message": {"content": text}}]}).encode())
                with self.assertRaisesRegex(ModelError, "未返回有效文本"):
                    self.models.reply("取个名字")
                self.assertFalse(self.models._history)

    @patch("heybox.models.Timer")
    def test_reset_drops_model_history_and_pending_timer(self, timer):
        self.models.reply("旧问题")
        self.models.reset()
        timer.return_value.cancel.assert_called_once()
        self.models.reply("新问题")
        messages = json.loads(self.server.calls[-1][2])["messages"]
        self.assertEqual(messages[1:], [{"role": "user", "content": "新问题"}])

    def test_bad_configs(self):
        for url in ["http://localhost:8000/v1", "http://[::1]:11434/v1",
                    "http://192.168.1.10/v1", "https://example.org/v1"]:
            Endpoint(url, "x")
        for url in ["http://192.169.1.10/v1", "http://localhost.example.org",
                    "https://user:private@example.org/v1", "http://@localhost",
                    "https://example.org:99999", "https://example.org/v1?private",
                    "https://example.org/#private", "http://localhost/\nprivate",
                    "file:///private", "http://[private"]:
            with self.subTest(url=url), self.assertRaises(ModelError) as error:
                Endpoint(url, "x")
            self.assertNotIn("private", str(error.exception))
        with self.assertRaises(ModelError):
            Endpoint(self.address, "x", "invalid\r\nheader")
        self.assertNotIn("stub-a", repr(self.models.asr))

    def test_redirect_and_errors_are_private(self):
        for status in [307, 401, 500]:
            self.server.result = (status, b"private provider details")
            with self.assertRaisesRegex(ModelError, f"HTTP {status}") as error:
                self.models.speak("private question")
            self.assertNotIn("private", str(error.exception))
            self.assertNotIn("stub-b", str(error.exception))
        self.assertEqual(len(self.server.calls), 3)

    def test_bad_or_oversized_responses(self):
        for data in [b'{"choices":[]}', b"invalid", b" " * ((1 << 20) + 1)]:
            self.server.result = (200, data)
            with self.assertRaises(ModelError):
                self.models.reply("private question")
        self.server.result = (200, b'{"text":" "}')
        with self.assertRaises(ModelError):
            self.models.transcribe(silence())
        with self.assertRaises(ModelError):
            self.models.speak("private question")
        self.assertFalse(self.models._history)
