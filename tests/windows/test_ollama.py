"""Run the PowerShell client against an ephemeral loopback service. No Ollama required."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest


PWSH = shutil.which("pwsh")
SCRIPT = Path(__file__).resolve().parents[2] / "scripts/windows/HeyBox-Ollama.ps1"
MODEL = "demo/local:4b"
TAGS, CHAT, PS = "/api/tags", "/v1/chat/completions", "/api/ps"


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, self.headers, body))
        status, payload = self.server.responses.get(self.path, (404, {}))
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        if 300 <= status < 400:
            self.send_header("Location", "/redirected")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_POST = do_GET


@unittest.skipUnless(PWSH, "pwsh is not on PATH")
class OllamaTest(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.server = self.enterContext(HTTPServer(("127.0.0.1", 0), FakeOllama))
        self.server.calls = []
        self.server.responses = {
            TAGS: (200, {"models": [
                {"name": MODEL}, {"name": "demo:cloud"}, {"name": "demo:4b-cloud"},
                {"name": "alias", "remote_model": "remote"}, {"name": "other", "remote_host": "remote"},
                {"name": "invalid name"},
            ]}),
            CHAT: (200, {"choices": [{"message": {"content": "private-response"}}]}),
            PS: (200, {"models": [{"name": MODEL, "size_vram": 128 * 1048576}]}),
        }
        thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def invoke(self, action, *args, success=True):
        self.server.calls.clear()
        env = dict(os.environ, HOME=self.home, POWERSHELL_TELEMETRY_OPTOUT="1",
                   POWERSHELL_UPDATECHECK="Off", DOTNET_CLI_TELEMETRY_OPTOUT="1", NO_COLOR="1")
        result = subprocess.run(
            [PWSH, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(SCRIPT),
             "-Port", str(self.server.server_port), "-Action", action, *args],
            cwd=self.home, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", timeout=15)
        output = result.stdout + result.stderr
        self.assertNotIn("private-response", output)
        self.assertEqual(result.returncode == 0, success, output)
        return output

    def routes(self):
        return [(method, path) for method, path, _, _ in self.server.calls]

    def test_lists_local_models_only(self):
        self.assertEqual(self.invoke("Models").strip(), MODEL)
        self.assertEqual(self.routes(), [("GET", TAGS)])

    def test_chat_request_and_gpu_report(self):
        output = self.invoke("Test", "-Model", MODEL)
        self.assertIn("128 MiB", output)
        self.assertEqual(self.routes(), [("GET", TAGS), ("POST", CHAT), ("GET", PS)])
        _, _, headers, body = self.server.calls[1]
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(json.loads(body.decode("utf-8")), {
            "model": MODEL, "messages": [
                {"role": "system", "content": "请用一句简短的中文回答。"},
                {"role": "user", "content": "请说你好。"},
            ]})

    def test_cloud_and_unknown_models_never_receive_a_prompt(self):
        for name in ("demo:cloud", "alias", "missing"):
            with self.subTest(name=name):
                self.invoke("Test", "-Model", name, success=False)
                self.assertEqual(self.routes(), [("GET", TAGS)])

    def test_rejects_lan_without_opt_in(self):
        output = self.invoke("Models", "-Address", "192.168.1.20", success=False)
        self.assertIn("-AllowLan", output)
        self.assertEqual(self.routes(), [])

    def test_chat_errors_and_redirects_do_not_leak_or_retry(self):
        for status, payload in [(307, {}), (503, {"error": "private-response"}),
                                (200, b"private-response"), (200, {"choices": [{"message": {"content": " "}}]})]:
            with self.subTest(status=status, payload=payload):
                self.server.responses[CHAT] = status, payload
                self.invoke("Test", "-Model", MODEL, success=False)
                self.assertEqual(self.routes(), [("GET", TAGS), ("POST", CHAT)])

    def test_gpu_report_is_optional(self):
        self.server.responses[PS] = 500, {"error": "private-response"}
        self.invoke("Test", "-Model", MODEL)
        self.assertEqual(self.routes()[-1], ("GET", PS))

    def test_dialogue_carries_context_and_checks_answer(self):
        self.server.responses["/v1/models"] = 200, {"data": [{"id": MODEL}]}
        self.server.responses[CHAT] = 200, {"choices": [{"message": {"content": "栗子。"}}]}
        output = self.invoke("Dialogue", "-Model", MODEL)
        self.assertIn("追问通过", output)
        self.assertNotIn("栗子", output)
        prompts = [json.loads(body)["messages"] for _, path, _, body in self.server.calls if path == CHAT]
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[1][:2], prompts[0])
        self.assertEqual(prompts[1][2], {"role": "assistant", "content": "栗子。"})
        self.assertEqual(prompts[1][3]["role"], "user")
        self.assertNotIn("栗子", prompts[1][3]["content"])

    def test_dialogue_requires_exact_catalog_id_and_expected_reply(self):
        self.server.responses["/v1/models"] = 200, {"data": [{"id": MODEL.upper()}]}
        self.invoke("Dialogue", "-Model", MODEL, success=False)
        self.assertEqual(self.routes(), [("GET", TAGS), ("GET", "/v1/models")])
        self.server.responses["/v1/models"] = 200, {"data": [{"id": MODEL}]}
        self.invoke("Dialogue", "-Model", MODEL, success=False)
        self.assertEqual(self.routes().count(("POST", CHAT)), 2)

    def test_dialogue_stops_before_replaying_inline_thinking(self):
        self.server.responses["/v1/models"] = 200, {"data": [{"id": MODEL}]}
        for text in ("<Think>private-response</Think>记住了。", "private-response</analysis>"):
            with self.subTest(text=text):
                self.server.responses[CHAT] = 200, {"choices": [{"message": {"content": text}}]}
                output = self.invoke("Dialogue", "-Model", MODEL, success=False)
                self.assertIn("思考标签", output)
                self.assertEqual(self.routes(), [("GET", TAGS), ("GET", "/v1/models"), ("POST", CHAT)])
                self.assertEqual(set(json.loads(self.server.calls[-1][3])), {"model", "messages"})


if __name__ == "__main__":
    unittest.main()
