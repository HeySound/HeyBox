"""ALSA inventory without driver or hardware dependencies."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import miniaudio as ma
from heybox import devices


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cards = self.root / "cards"
        self.pcm = self.root / "pcm"
        self.cards.write_text(" 0 [PCH   ]: HDA-Intel - Built-in\n"
                              " 1 [pcsp  ]: PC-Speaker - pcsp\n"
                              " 2 [USB   ]: USB-Audio - Desk Mic\n"
                              "             at usb-0000:00:14.0\n")
        self.pcm.write_text("00-00: Analog : Analog : playback 1 : capture 1\n"
                            "00-02: Mic : Mic : capture 1\n"
                            "00-03: HDMI : HDMI : playback 1\n"
                            "01-00: Speaker : pcsp : playback 1\n"
                            "02-00: USB Audio : USB Audio : playback 1 : capture 1\n")

    def test_capture_and_playback_without_probing_streams(self):
        with patch.object(ma, "Devices", side_effect=AssertionError):
            result = devices.linux_devices(self.root)
        for key in ("speaker", "mic"):
            self.assertEqual(len(result[key]), 3)
            self.assertEqual(result[key]["Desk Mic · USB Audio [USB:0]"], "plughw:CARD=USB,DEV=0")
        self.assertNotIn("Built-in · HDMI [PCH:3]", result["mic"])
        self.assertNotIn("Built-in · Mic [PCH:2]", result["speaker"])

    def test_usb_reordered(self):
        previous = devices.linux_devices(self.root)
        self.cards.write_text(self.cards.read_text().replace(" 2 [USB", " 10 [USB"))
        self.pcm.write_text(self.pcm.read_text().replace("02-00:", "10-00:"))
        self.assertEqual(devices.linux_devices(self.root), previous)

    def test_ignore_missing_and_invalid_cards(self):
        self.cards.write_text(" 2 [bad/name ]: USB-Audio - Example\n")
        self.assertEqual(devices.linux_devices(self.root), {"mic": {}, "speaker": {}})

    def test_id_layout(self):
        name = "plughw:CARD=USB,DEV=0"
        raw = bytes(ma.ffi.buffer(devices.device_id(name)))
        self.assertTrue(raw.startswith(name.encode() + b"\x00"))
        self.assertIsNone(devices.device_id(None))
        with self.assertRaises(ValueError):
            devices.device_id("file:path")
