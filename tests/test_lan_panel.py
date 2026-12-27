"""Exercise panel -> staged settings -> live clients without a LAN or audio hardware."""
from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from heybox import assistant, server, settings
from heybox.models import ModelError


SECRETS = {key: "stub-" + key for key in settings.SECRETS}


def endpoints(host):
    return {f"{name}_url": f"http://{host}:{port}" + ("" if name == "music" else "/v1")
            for name, port in [("asr", 8000), ("chat", 11434), ("tts", 8091),
                               ("agent", 18789), ("music", 14040)]}


def profile(host):
    return dict(endpoints(host), **SECRETS, local_asr=False, local_tts=False,
                dialog="openclaw", music_username="tester")


class LanPanelTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.enterContext(patch.dict(os.environ, TRIM_PKGETC=str(root)))
        for method in ("getaddrinfo", "create_connection"):
            guard = self.enterContext(patch.object(socket, method, side_effect=AssertionError(method)))
            self.addCleanup(guard.assert_not_called)
        self.enterContext(patch.object(assistant, "Wake"))
        self.enterContext(patch.object(assistant, "open_devices"))
        self.live = assistant.LiveAudio(settings.load(), Mock(), self.enterContext(ExitStack()))
        self.worker = server.Worker()
        self.child = self.worker.process = Mock()
        self.child.poll.return_value = None
        # Only replace the interprocess pipe. Exercise the actual candidate read and application.
        self.child.stdin.write.side_effect = self.reload
        self.address = str(root / "panel.sock")
        panel = self.enterContext(server.Server(self.address, self.worker))
        thread = threading.Thread(target=panel.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(panel.shutdown)

    def reload(self, line):
        self.assertEqual(line, b"reload\n")
        self.worker._ack(self.child, self.live.reload())

    def request(self, route, payload=None, expected=200):
        headers = {"X-Trim-Userid": "42", "X-Trim-Isadmin": "true", "X-HeyBox": "1",
                   "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}
        with socket.socket(socket.AF_UNIX) as local:
            local.settimeout(3)
            local.connect(self.address)
            conn = http.client.HTTPConnection("localhost")
            conn.sock = local
            conn.request("GET" if payload is None else "POST", server.PREFIX + route,
                         None if payload is None else json.dumps(payload), headers)
            with conn.getresponse() as response:
                raw = response.read()
                self.assertEqual(response.status, expected, raw)
                for secret in SECRETS.values():
                    self.assertNotIn(secret.encode(), raw)
                return json.loads(raw)

    def save(self, changes, expected=200):
        prior = self.request("/settings")
        result = self.request("/save", dict(changes, revision=prior["revision"]), expected)
        self.assertFalse(settings.pending_path().exists())
        self.assertEqual(self.request("/settings"), result if expected == 200 else prior)
        self.assertEqual(settings.load(), self.live.config)
        return result

    def test_http_lan_and_loopback_round_trip_for_every_service(self):
        hosts = ["localhost", "127.0.0.1", "[::1]", "10.34.56.78", "172.16.0.2", "172.31.255.254",
                 "192.168.5.9", "[fc00::8]", "[fd42:1234::8]",
                 "GPU.local", "gpu.lan", "ollama", "gpu.home.arpa"]
        for host in hosts:
            with self.subTest(host=host):
                result = self.save(profile(host))
                self.assertEqual(set(result["saved"]), settings.SECRETS)
                for field, value in endpoints(host).items():
                    self.assertEqual(result["settings"][field], value)
                current = self.live.assistant
                for name in ("asr", "chat", "tts"):
                    self.assertEqual(getattr(current.models, name).base_url, endpoints(host)[name + "_url"])
                self.assertEqual(current.harness.agent.endpoint.base_url, endpoints(host)["agent_url"])
                self.assertEqual(current.harness.music._url.geturl(), endpoints(host)["music_url"])
        self.assertEqual(self.child.stdin.write.call_count, len(hosts))

    def test_switching_hosts_never_reuses_saved_secrets(self):
        self.save(profile("127.0.0.1"))
        changed = endpoints("192.168.12.40")
        # Active bridge and agent require replacement credentials or explicit deactivation.
        self.save({"music_url": changed["music_url"]}, 400)
        self.save({"agent_url": changed["agent_url"]}, 400)
        result = self.save(dict(changed, music_username="", dialog="model"))
        self.assertFalse(result["saved"])
        self.assertTrue(all(settings.load()[name] == "" for name in SECRETS))
        current = self.live.assistant
        self.assertIsNone(current.harness.music)
        self.assertIsNone(current.harness.agent)
        self.request("/ping", {}, 400)
        self.request("/agent-check", {}, 400)
        with patch.object(http.client.HTTPConnection, "request", autospec=True,
                          side_effect=OSError("simulated offline")) as send:
            for endpoint in (current.models.asr, current.models.chat, current.models.tts):
                with self.assertRaises(ModelError):
                    endpoint.post("测试", "/check", b"{}", "application/json")
                conn, _, _, _, headers = send.call_args.args
                self.assertEqual(conn.host, "192.168.12.40")
                self.assertNotIn("Authorization", headers)
            self.assertEqual(send.call_count, 3)

    def test_moving_one_endpoint_never_clears_other_services(self):
        self.save(profile("localhost"))
        for target in ["http://localhost:8088/v1", "http://localhost:8088/another/v1"]:
            with self.subTest(target=target):
                result = self.save({"asr_url": target})
                self.assertEqual(set(result["saved"]), settings.SECRETS - {"asr_key"})
                self.assertFalse(self.live.assistant.models.asr.api_key)
                self.assertEqual(self.live.assistant.models.chat.api_key, SECRETS["chat_key"])
                self.save({"asr_key": SECRETS["asr_key"]})

    def test_public_http_never_reaches_live_worker(self):
        self.save(profile("localhost"))
        before = settings.path().read_bytes()
        self.child.stdin.write.reset_mock()
        for host in ["8.8.8.8", "172.15.255.255", "172.32.0.1", "[2606:4700:4700::1111]", "example.org"]:
            for field, value in endpoints(host).items():
                with self.subTest(field=field, host=host):
                    self.save({field: value, **SECRETS}, 400)
                    self.assertEqual(settings.path().read_bytes(), before)
        self.child.stdin.write.assert_not_called()
