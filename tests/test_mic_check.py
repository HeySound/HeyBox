"""Self-test hardware is synthetic. No ambient audio or network access."""
import json
from pathlib import Path
import queue
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

from heybox import audio, mic_check, mixer, server, settings

SILENCE = bytes(audio.FRAME * 2)
USB = "USB Voice · USB Audio [TEST:0]"
MIXER = """Simple mixer control 'PCM',0
  Capabilities: pvolume pswitch pswitch-joined
  Playback channels: Front Left - Front Right
  Mono: Playback [on]
  Front Left: Playback 14 [30%] [-20.17dB]
  Front Right: Playback 14 [30%] [-20.17dB]
Simple mixer control 'Mic',0
  Limits: Playback 0 - 64 Capture 0 - 64
  Mono: Playback 0 [0%] [-42.00dB] [off] Capture 41 [64%] [-10.00dB] [on]
Simple mixer control 'Mic Boost',0
  Mono: Capture 0 [0%] [off]
"""


class MixerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(mixer.sys, "platform", "linux"))
        self.which = self.enterContext(patch.object(mixer.shutil, "which", return_value="/usr/bin/amixer"))
        self.run = self.enterContext(patch.object(mixer.subprocess, "run"))
        self.run.return_value.stdout = MIXER.encode()
        self.card(2, "TEST")

    def card(self, number, name):
        with (self.root / "cards").open("a") as f:
            f.write(f" {number} [{name} ]: USB-Audio - USB Voice\n")
        with (self.root / "pcm").open("a") as f:
            f.write(f"{number:02}-00: USB Audio : USB Audio : playback 1 : capture 1\n")
        (self.root / name).mkdir()
        (self.root / name / "usbmixer").touch()

    def test_read_only_once_for_same_usb_card_isolate_capture_and_playback(self):
        info = mixer.inspect(dict(mic=USB, speaker=USB), self.root)
        self.assertEqual(info, {"mic": {"percent":64, "muted":False, "db":-10.0},
                                "speaker": {"percent":30, "muted":False, "db":-20.17}, "pair":USB})
        self.run.assert_called_once_with(["/usr/bin/amixer", "-c", "TEST", "scontents"], timeout=1, check=True,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, env={"LC_ALL":"C"})

    def test_mute_unknown_or_missing_controls_do_not_imply_zero(self):
        self.assertTrue(mixer.levels(MIXER.replace("Mono: Playback [on]", "Mono: Playback [off]"), "speaker")["muted"])
        self.assertTrue(mixer.levels(MIXER.replace("dB] [on]", "dB] [off]"), "mic")["muted"])
        self.assertFalse(mixer.levels(MIXER.replace("dB] [on]", "dB] [off]"), "speaker")["muted"])
        self.which.return_value = None
        info = mixer.inspect(dict(mic=USB, speaker=""), self.root)
        self.assertEqual(info["mic"], {"percent":None, "muted":None, "db":None})
        self.assertIsNone(info["speaker"])
        self.run.assert_not_called()

    def test_no_auto_selection_no_untrusted_pcm_and_ambiguous_pair_not_suggested(self):
        cfg = dict(mic="plughw:CARD=TEST,DEV=0", speaker="")
        self.assertEqual(mixer.inspect(cfg, self.root), {"mic":None, "speaker":None, "pair":USB})
        self.card(4, "ANOTHER")
        self.assertEqual(mixer.inspect(cfg, self.root)["pair"], "")
        self.assertEqual(mixer.read_card("TEST;echo"), "")
        self.run.assert_not_called()


class MicrophoneTests(unittest.TestCase):
    def setUp(self):
        self.config = dict(mic=USB, wake=[*settings.WORDS, "你好小星"])
        self.enterContext(patch.object(audio, "devices", return_value={"mic":{USB:"plughw:CARD=TEST,DEV=0"}}))
        self.enterContext(patch.object(audio.ma, "PlaybackDevice", side_effect=AssertionError))
        self.enterContext(patch.object(settings, "load", side_effect=AssertionError))
        self.enterContext(patch("socket.socket", side_effect=AssertionError))
        self.capture = self.enterContext(patch.object(audio.ma, "CaptureDevice"))
        self.start = self.capture.return_value.__enter__.return_value.start
        self.standard, self.boosted = Mock(), Mock()
        self.standard.feed.return_value = self.boosted.feed.return_value = False
        self.detectors = self.enterContext(patch.object(audio, "Wake", side_effect=[self.standard, self.boosted]))

    def test_real_recorder_vad_progress_exact_limit_no_speaker_or_services(self):
        def chunks(feed):
            # An odd-byte callback boundary and extra PCM beyond the eight-second limit.
            feed.send(b"\0")
            feed.send((SILENCE * 400)[1:] + b"\xff\x7f" * 640)
        self.start.side_effect = chunks
        updates, alarm = [], Mock()
        report = mic_check.check(self.config, updates.append, arm_timeout=alarm)
        alarm.assert_called_once_with(9)
        self.detectors.assert_has_calls([call(self.config["wake"]), call(self.config["wake"], boost=True)])
        self.assertEqual(self.standard.feed.call_count, 440)
        self.assertEqual(self.boosted.feed.call_count, 440)
        device = self.capture.call_args.kwargs
        self.assertTrue(bytes(audio.ma.ffi.buffer(device["device_id"])).startswith(b"plughw:CARD=TEST,DEV=0\0"))
        self.assertEqual((device["sample_rate"], device["nchannels"]), (16000, 1))
        self.capture.return_value.__exit__.assert_called_once()
        self.assertEqual([r["ms"] for r in updates], list(range(0, 8001, 200)))
        self.assertTrue(all(server.valid_mic_reading(r, 3) for r in updates))
        self.assertEqual(report, dict(ms=8000, level=0, rms=0, peak=0, clipped_ms=0,
                                     speech_ms=0, hits=0, boosted_hits=0))

    def test_signed_peak_rms_window_and_independent_preset_custom_bits(self):
        self.standard.matched = self.config["wake"][2]
        self.standard.feed.side_effect = [True, False, False]
        self.boosted.matched = self.config["wake"][0]
        self.boosted.feed.side_effect = [False, True, False]
        meter = mic_check.Measurement(self.config["wake"])
        meter.feed(np.full(audio.FRAME, -32768, dtype="<i2").tobytes())
        first = meter.stats()
        self.assertEqual((first["peak"], first["level"], first["rms"], first["clipped_ms"]), (32768, 32768, 32768, 20))
        meter.feed(SILENCE)
        report = meter.stats()
        self.assertEqual((report["level"], report["rms"], report["peak"]), (0, 23170, 32768))
        self.assertEqual((report["hits"], report["boosted_hits"]), (4, 1))
        self.assertTrue(server.valid_mic_reading(json.loads(json.dumps(report)), 3))

    def test_deadline_ends_early_and_flushes_spotters_after_release(self):
        released = []
        self.capture.return_value.__exit__.side_effect = lambda *_: released.append(True)
        self.standard.feed.side_effect = lambda _: bool(released)
        self.standard.matched = settings.WORDS[1]
        with patch.object(audio.Recorder, "frame", side_effect=[SILENCE, TimeoutError]):
            report = mic_check.check(self.config, lambda r: None)
        self.assertEqual((report["ms"], report["hits"], report["speech_ms"]), (20, 2, 0))
        self.assertEqual(self.standard.feed.call_count, 41)

    def test_device_absent_never_falls_back(self):
        for name in ("", "unknown", "plughw:CARD=TEST,DEV=0"):
            with self.assertRaises(mic_check.MissingInput):
                mic_check.check(dict(self.config, mic=name), Mock())
        self.capture.assert_not_called()
        self.detectors.assert_not_called()

    def test_hung_or_busy_device_is_released_and_not_a_successful_silence(self):
        with patch.object(audio.Recorder, "frame", side_effect=TimeoutError), self.assertRaises(audio.AudioError):
            mic_check.check(self.config, Mock())
        self.capture.return_value.__exit__.assert_called_once()
        self.detectors.side_effect = [self.standard, self.boosted]
        self.start.side_effect = OSError("private")
        with self.assertRaises(OSError):
            mic_check.check(self.config, Mock())
        self.assertEqual(self.capture.return_value.__exit__.call_count, 2)

    def test_wall_clock_bound_applies_to_recorder_queue_wait(self):
        rec = audio.Recorder()
        with patch.object(audio, "monotonic", side_effect=[2.75, 3.0]), \
                patch.object(rec.q, "get", side_effect=queue.Empty) as get, self.assertRaises(TimeoutError):
            rec.frame(deadline=3.0)
        get.assert_called_once_with(timeout=0.25)
