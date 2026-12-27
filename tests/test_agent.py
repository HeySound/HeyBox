"""Loopback protocol verification with a stub gateway and no installed agent."""
import json
from http.server import HTTPServer, BaseHTTPRequestHandler
import threading
import unittest
from unittest.mock import patch

from heybox.agent import OpenClaw
from heybox.models import Endpoint, ModelError


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply(None, self.server.catalog)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.reply(body, self.server.answer)

    def reply(self, body, result):
        self.server.calls.append((self.path, self.headers.get("Authorization"), body))
        status, payload = result
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class AgentTest(unittest.TestCase):
    def setUp(self):
        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.address = f"http://127.0.0.1:{server.server_port}/v1/"
        self.bot = OpenClaw(Endpoint(self.address, "openclaw/heybox", "test-only"))
        self.server = server
        server.calls = []
        server.catalog = 200, {"data": [{"id": "openclaw/heybox"}]}
        server.answer = 200, {"choices": [{"message": {"content": "好。"}}]}

    def test_reject_default_target_or_uncredentialed_requests(self):
        for target in ["openclaw/main", "openclaw/default", "openclaw/../../test",
                       "openclaw/HeyBox", "other", "openclaw/"]:
            with self.subTest(target=target), self.assertRaises(ModelError):
                OpenClaw(Endpoint(self.address, target, "test-only"))
        with self.assertRaises(ModelError):
            OpenClaw(Endpoint(self.address, "openclaw/heybox"))
        for question in ["", "  /new", "／reset", "!test"]:
            with self.assertRaises(ModelError):
                self.bot.reply(question)
        self.assertFalse(self.server.calls)

    def test_catalog_required_before_every_turn_and_no_retries(self):
        self.assertEqual(self.bot.reply("第一个问题"), "好。")
        for status, catalog in [(200, {"data": [{"id": "openclaw/default"}]}),
                                (200, {"data": None}), (401, "private"), (404, "private")]:
            self.server.catalog = status, catalog
            with self.assertRaises(ModelError) as error:
                self.bot.reply("不要转发")
            self.assertNotIn("private", str(error.exception))
        self.assertEqual([row[0] for row in self.server.calls],
                         ["/v1/models", "/v1/chat/completions"] + ["/v1/models"] * 4)
        self.assertTrue(all(row[1] == "Bearer test-only" for row in self.server.calls))

    @patch("heybox.agent.monotonic")
    def test_session_continuity_rotation_and_reset(self, now):
        for timestamp in [10, 200, 500]:
            now.return_value = timestamp
            self.bot.reply(str(timestamp))
        self.bot.reset()
        self.bot.reply("从头开始")
        payloads = [row[2] for row in self.server.calls if row[2] is not None]
        users = [p["user"] for p in payloads]
        self.assertEqual(users[0], users[1])
        self.assertEqual(len(set(users)), 3)
        self.assertEqual(payloads[1], {
            "model": "openclaw/heybox", "stream": False, "user": users[0],
            "messages": [{"role": "user", "content": "200"}],
        })

    def test_tool_calls_are_never_executed_or_spoken(self):
        self.server.answer = 200, {"choices": [{"message": {"tool_calls": [{"name": "private"}]}}]}
        with self.assertRaises(ModelError) as error:
            self.bot.reply("你好")
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(len(self.server.calls), 2)
