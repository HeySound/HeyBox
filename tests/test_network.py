"""Synthetic Linux interface data and mocked providers. No host network required."""
import json
import socket
import struct
import unittest
from unittest.mock import MagicMock, call, patch

from heybox import network, settings
from heybox.agent import OpenClaw
from heybox.models import Endpoint, ModelError
from heybox.music import Music, MusicError, Track


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.names = self.enterContext(patch("socket.if_nameindex"))
        self.socket = self.enterContext(patch("socket.socket"))
        self.ioctl = self.enterContext(patch("fcntl.ioctl"))

    def test_validate_only_syntax_when_loading_saved_config(self):
        for name in ("", "enp1s0", "bond0.42", "br-fn_docker", "a" * 15):
            self.assertEqual(network.validate(name), name)
            Endpoint("https://provider.invalid", "chat", network=name)
            Music("https://bridge.invalid", "name", "stub", network=name)
        for name in (None, [], {}, False, 1, " ", ".", "..", "../eth0", "eth0/1",
                     "en0\n", "en0\0", "网卡", "eth:0", "a" * 16):
            with self.subTest(name=name), self.assertRaises(ValueError):
                network.validate(name)
        self.names.assert_not_called()
        self.socket.assert_not_called()

    def test_macos_and_unavailable_enumeration(self):
        with patch("sys.platform", "darwin"):
            self.assertEqual(network.interfaces(), {})
            self.socket.assert_not_called()
        with patch("sys.platform", "linux"):
            self.names.side_effect = OSError("private")
            self.assertEqual(network.interfaces(), {})
            with self.assertRaises(OSError) as error:
                network.source("enp1s0", "provider.invalid")
            self.assertNotIn("private", str(error.exception))

    @patch("sys.platform", "linux")
    def test_linux_ioctl_layout_and_filters(self):
        flags = {"lo": 0x49, "down": 0x40, "unplugged": 1}
        addresses = {"enp1s0": "192.0.2.17", "bond0.42": "192.0.2.33",
                     "loop": "127.0.0.2", "unset": "0.0.0.0", "multi": "224.0.0.1"}
        self.names.return_value = list(enumerate([*flags, *addresses, "gone", "v6", "bad/name"]))
        self.socket.return_value.__enter__.return_value.fileno.return_value = 123

        def ioctl(fd, code, data):
            self.assertEqual(fd, 123)
            name = data[:16].split(b"\0", 1)[0].decode("ascii")
            self.assertEqual(data, struct.pack("16s24x", name.encode("ascii")))
            if name == "gone":
                raise OSError
            if code == 0x8913:
                return data[:16] + struct.pack("H22x", flags.get(name, 0x41))
            self.assertEqual(code, 0x8915)
            if name == "v6":
                raise OSError
            return data[:16] + struct.pack("H2x4s16x", socket.AF_INET, socket.inet_aton(addresses[name]))

        self.ioctl.side_effect = ioctl
        self.assertEqual(network.interfaces(), {"enp1s0": "192.0.2.17", "bond0.42": "192.0.2.33"})
        self.socket.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)

    def test_auto_and_loopback_never_need_the_selected_device(self):
        with patch("heybox.network.interfaces") as interfaces:
            self.assertIsNone(network.source("", "provider.invalid"))
            for address in ("localhost", "LOCALHOST", "localhost.", "127.0.0.42",
                            "::1", "::ffff:127.0.0.1"):
                self.assertIsNone(network.source("gone", address))
            interfaces.assert_not_called()
            interfaces.return_value = {"enp1s0": "192.0.2.17"}
            for address in ("localhost.invalid", "198.51.100.3"):
                self.assertEqual(network.source("enp1s0", address), ("192.0.2.17", 0))
            with self.assertRaises(OSError):
                network.source("gone", "provider.invalid")


def response(data):
    context = MagicMock()
    result = context.__enter__.return_value
    result.status = 200
    result.length = None
    result.headers.get_content_type.return_value = "application/json"
    result.read.return_value = json.dumps(data).encode()
    return context


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.interfaces = self.enterContext(patch("heybox.network.interfaces"))
        self.model = self.enterContext(patch("heybox.models.HTTPSConnection"))
        self.music = self.enterContext(patch("http.client.HTTPSConnection"))
        self.interfaces.return_value = {"eth0": "192.0.2.17"}

    def test_agent_catalog_and_model_post_use_current_address(self):
        self.interfaces.side_effect = [{"eth0": "192.0.2.17"}, {"eth0": "192.0.2.20"}]
        self.model.return_value.getresponse.side_effect = [
            response({"data": [{"id": "openclaw/heybox"}]}),
            response({"choices": [{"message": {"content": "好"}}]}),
        ]
        bot = OpenClaw(Endpoint("https://agent.invalid:444/v1", "openclaw/heybox", "stub",
                                network="eth0"))
        self.assertEqual(bot.reply("你好"), "好")
        self.assertEqual(self.model.call_args_list, [
            call("agent.invalid", 444, timeout=8, source_address=("192.0.2.17", 0)),
            call("agent.invalid", 444, timeout=60, source_address=("192.0.2.20", 0)),
        ])

    def test_bridge_metadata_and_stream_use_selected_source(self):
        metadata = response({"subsonic-response": {"status": "ok"}})
        stream = response({})
        audio = stream.__enter__.return_value
        audio.headers.get_content_type.return_value = "audio/wav"
        audio.read.return_value = b"synthetic"
        self.music.return_value.getresponse.side_effect = [metadata, stream]
        bridge = Music("https://bridge.invalid", "name", "stub", network="eth0")
        bridge.ping()
        self.assertEqual(bridge.download(Track("1", "song", "artist")), b"synthetic")
        self.assertEqual(self.music.call_args_list, [
            call("bridge.invalid", 443, timeout=8, source_address=("192.0.2.17", 0)),
            call("bridge.invalid", 443, timeout=30, source_address=("192.0.2.17", 0)),
        ])

    def test_missing_device_stops_before_connecting(self):
        target = Endpoint("https://private.invalid", "chat", "stub", network="private")
        bridge = Music("https://private.invalid", "name", "stub", network="private")
        for run, exception in ((target.list_models, ModelError), (bridge.ping, MusicError)):
            with self.assertRaises(exception) as error:
                run()
            self.assertNotIn("private", str(error.exception))
            self.assertNotIn("stub", str(error.exception))
        self.model.assert_not_called()
        self.music.assert_not_called()

    def test_saved_adapter_can_be_missing_when_loading_all_services(self):
        saved = {
            "network": "detached", "agent_key": "stub", "dialog": "openclaw",
            "music_username": "name", "music_password": "stub",
            **{f"{key}_url": f"https://{key}.invalid" for key in
               ("asr", "chat", "tts", "agent", "music")},
        }
        with patch("heybox.settings.path") as path:
            path.return_value.read_bytes.return_value = json.dumps(saved).encode()
            config = settings.load()
        self.assertEqual(config["network"], "detached")
        models = settings.models(config)
        bot = settings.agent(config)
        bridge = settings.music(config)
        self.interfaces.assert_not_called()
        for endpoint in (models.asr, models.chat, models.tts, bot.endpoint):
            with self.assertRaises(ModelError):
                endpoint.list_models()
        with self.assertRaises(MusicError):
            bridge.ping()
        self.model.assert_not_called()
        self.music.assert_not_called()

    def test_failed_bind_is_private_and_never_retried_unbound(self):
        target = Endpoint("https://chat.invalid", "chat", network="eth0")
        bridge = Music("https://bridge.invalid", "name", "stub", network="eth0")
        for client, run, exception in ((self.model, target.list_models, ModelError),
                                       (self.music, bridge.ping, MusicError)):
            client.return_value.request.side_effect = OSError("private bind details")
            with self.assertRaises(exception) as error:
                run()
            self.assertNotIn("private", str(error.exception))
            client.assert_called_once()
            self.assertEqual(client.call_args.kwargs["source_address"], ("192.0.2.17", 0))
            client.return_value.close.assert_called_once()

    def test_explicit_network_does_not_change_local_connections(self):
        with patch("heybox.models.HTTPConnection") as model, patch("http.client.HTTPConnection") as music:
            for url, client, bridge in [("http://localhost", model, music),
                                        ("https://[::1]", self.model, self.music)]:
                client.return_value.getresponse.return_value = response({})
                bridge.return_value.getresponse.return_value = response({"subsonic-response": {"status": "ok"}})
                Endpoint(url, "chat", network="gone").list_models()
                Music(url, "name", "stub", network="gone").ping()
                self.assertIsNone(client.call_args.kwargs["source_address"])
                self.assertIsNone(bridge.call_args.kwargs["source_address"])
        self.interfaces.assert_not_called()

    def test_lan_dns_pins_private_ip_per_connection_and_preserves_host(self):
        with patch("socket.getaddrinfo") as dns, patch("heybox.models.HTTPConnection") as model, \
                patch("http.client.HTTPConnection") as music:
            dns.side_effect = [
                [(socket.AF_INET6, 1, 0, "", ("fd12::6", 8000, 0, 0)),
                 (socket.AF_INET, 1, 0, "", ("192.168.1.20", 8000))],
                [(socket.AF_INET, 1, 0, "", ("192.168.1.24", 8000))],
                [(socket.AF_INET, 1, 0, "", ("10.20.0.4", 14040))],
            ]
            model.return_value.getresponse.return_value = response({})
            music.return_value.getresponse.return_value = response({"subsonic-response": {"status": "ok"}})
            chat = Endpoint("http://gpu.local:8000/v1", "chat", network="eth0")
            bridge = Music("http://music.lan:14040", "name", "stub", network="eth0")
            dns.assert_not_called()
            chat.list_models()
            chat.post("对话", "/chat/completions", b"{}", "application/json")
            bridge.ping()
            self.assertEqual(dns.call_count, 3)
            self.assertEqual(model.call_args_list, [
                call("192.168.1.20", 8000, timeout=8, source_address=("192.0.2.17", 0)),
                call("192.168.1.24", 8000, timeout=60, source_address=("192.0.2.17", 0)),
            ])
            music.assert_called_once_with("10.20.0.4", 14040, timeout=8, source_address=("192.0.2.17", 0))
            self.assertEqual(model.return_value.request.call_args.args[3]["Host"], "gpu.local:8000")
            self.assertEqual(music.return_value.request.call_args.args[3]["Host"], "music.lan:14040")

    def test_lan_name_must_resolve_exclusively_to_private_addresses(self):
        with patch("socket.getaddrinfo") as dns, patch("heybox.models.HTTPConnection") as model, \
                patch("http.client.HTTPConnection") as music:
            bot = Endpoint("http://gpu.home.arpa", "chat", "stub")
            bridge = Music("http://nas", "name", "stub")
            for ips in [[], ["127.0.0.1"], ["::1"], ["8.8.8.8"], ["192.168.1.10", "8.8.8.8"],
                        ["::ffff:169.254.169.254"], ["fc01::1", "2001:db8::1"], None]:
                dns.return_value = [(0, 1, 0, "", (ip, 80)) for ip in ips or []]
                dns.side_effect = None if ips is not None else socket.gaierror("private details")
                for connect, error in [(bot.list_models, ModelError), (bridge.ping, MusicError)]:
                    with self.subTest(ips=ips), self.assertRaises(error) as caught:
                        connect()
                    self.assertNotIn("private", str(caught.exception))
            model.assert_not_called()
            music.assert_not_called()

    def test_http_literals_and_localhost_skip_name_lookup(self):
        with patch("socket.getaddrinfo") as dns, patch("heybox.models.HTTPConnection") as model:
            model.return_value.getresponse.return_value = response({})
            for host, expected in [("localhost.", "127.0.0.1"), ("127.0.0.42", "127.0.0.42"),
                                   ("[::1]", "::1"), ("[::ffff:10.0.0.2]", "10.0.0.2"),
                                   ("[fd12::2]", "fd12::2")]:
                Endpoint(f"http://{host}/v1", "chat").list_models()
                self.assertEqual(model.call_args.args, (expected, 80))
            with self.assertRaisesRegex(ModelError, "自动"):
                Endpoint("http://[fd12::2]", "chat", network="eth0").list_models()
            dns.assert_not_called()

    def test_ipv6_default_ports_and_http_host_header(self):
        for url, host, port in (("http://[::1]", "::1", 80), ("http://[fd12::abc]", "fd12::abc", 80),
                                ("https://[fd12::abc]", "fd12::abc", 443)):
            target = network.target(network.service_url(url), "")
            self.assertEqual((target.host, target.port), (host, port))
            if port == 80:
                self.assertEqual(target.headers, {"Host": f"[{host}]"})
            else:
                self.assertFalse(target.headers)

    def test_untrusted_or_ambiguous_plain_http_addresses_are_not_accepted(self):
        for authority in ("0.0.0.0", "169.254.169.254", "192.0.2.1", "100.64.0.1",
                          "224.0.0.1", "255.255.255.255", "[::]", "[ff02::1]", "[fe80::1]",
                          "[::ffff:1.1.1.1]", "[::1]suffix", "[fd12::1%en0]", "gpu..local",
                          "gpu.local.example.com", "gpu.lan:0", "gpu@nas.local", "gpu%2Elocal",
                          "127.1", "2130706433", "0x7f000001", "010.0.0.1"):
            with self.subTest(host=authority):
                with self.assertRaises(ModelError):
                    Endpoint(f"http://{authority}/v1", "chat")
                with self.assertRaises(MusicError):
                    Music(f"http://{authority}", "name", "stub")
