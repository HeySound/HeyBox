"""Music mode migrations, local-only binding and bounded diagnostics."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import numpy as np

from heybox import audio, builtin_music as builtin, music_check, settings
from heybox.music import DownloadCancel, Music, MusicError, MusicTimeout, Track


class MusicModeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, TRIM_PKGETC=str(self.root)))

    def test_new_and_legacy_libraries_are_distinct(self):
        self.assertIsInstance(settings.music(settings.load()), builtin.BuiltinMusic)
        self.assertFalse(settings.music(settings.load()).configured())
        old = dict(music_username="test", music_password="fixture")
        settings.path().write_text(json.dumps(old))
        legacy = settings.load()
        self.assertEqual(legacy["music_mode"], "external")
        self.assertIs(type(settings.music(legacy)), Music)
        settings.save(settings.merge(legacy, {"music_mode": "builtin"}))
        cfg = settings.load()
        self.assertIsInstance(settings.music(cfg), builtin.BuiltinMusic)
        self.assertEqual(cfg["music_password"], old["music_password"])
        self.assertNotIn("fixture", json.dumps(settings.public(cfg)))
        settings.save(settings.merge(cfg, {"music_mode": "external"}))
        self.assertNotIn("music_mode", json.loads(settings.path().read_text()))
        self.assertEqual(settings.load(), legacy)

    def test_invalid_settings_cannot_be_hidden_in_inactive_mode(self):
        for update in ({"music_mode": "remote"}, {"music_mode": "builtin", "music_password": "x"},
                       {"accessCode": "x"}, {"music_mode": "builtin", "music_url": "file:///tmp"}):
            with self.subTest(update=update), self.assertRaises((ValueError, MusicError)):
                settings.merge(settings.DEFAULTS, update)

    def test_only_explicit_local_binding_fields(self):
        params = dict(port="443", spki="a"*64, username="fixture", password="x", accessCode="")
        with patch.object(builtin, "_call", return_value=b'{"bound":true,"extra":"marker"}') as call:
            for change in ({"port": 443}, {"port": "0"}, {"spki": ""}, {"port": "65536"},
                           {"port": "127.0.0.1:443"}, {"password": ""}, {"url": "https://example.org"},
                           {"accessCode": ["x"]}, {"username": "a\nb"}):
                with self.subTest(change=change), self.assertRaises(MusicError):
                    builtin.manage("bind", {**params, **change})
            call.assert_not_called()
            self.assertEqual(builtin.manage("bind", params), {"bound": True})
            self.assertFalse(list(self.root.iterdir()))

    def test_cancellation_stops_pipe_and_unknown_errors_are_redacted(self):
        script = self.root / "helper"
        script.write_text('#!/bin/sh\ncat >/dev/null\necho \'{"error":"private-marker"}\'\nexit 1\n')
        script.chmod(0o700)
        with patch.object(builtin, "HELPER", script):
            with self.assertRaisesRegex(MusicError, "^内置音桥未能完成请求$"):
                builtin.manage("status", {})
            script.write_text("#!/bin/sh\nexec sleep 15\n")
            token = DownloadCancel()
            timer = threading.Timer(0.15, token.cancel)
            timer.start()
            try:
                with self.assertRaisesRegex(MusicError, "取消"):
                    builtin._call("stream", {"id": "fixture"}, token)
            finally:
                timer.cancel()
                timer.join()

    def test_pipe_never_accepts_an_oversized_reply(self):
        script = self.root / "helper"
        script.write_text('#!/bin/sh\ncat >/dev/null\necho 123456789\n')
        script.chmod(0o700)
        with patch.object(builtin, "HELPER", script), patch.object(builtin, "_JSON_LIMIT", 6):
            with self.assertRaisesRegex(MusicError, "过大"):
                builtin.manage("status", {})

    def test_helper_reports_only_the_timed_out_operation(self):
        script = self.root / "helper"
        script.write_text('#!/bin/sh\ncat >/dev/null\necho \'{"error":"音乐读取超时"}\'\nexit 1\n')
        script.chmod(0o700)
        with patch.object(builtin, "HELPER", script):
            with self.assertRaisesRegex(MusicTimeout, "^搜索曲名超时$"):
                builtin._call("search3", {"query": "private-marker"})


class MusicCheckTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(settings.DEFAULTS, speaker="test speaker")
        self.client = self.enterContext(patch.object(settings, "music")).return_value
        self.song = Track("id", "private-title", "artist")
        self.client.search.return_value = self.client.random_songs.return_value = [self.song]
        self.client.download.return_value = audio.wav(bytes(5*16000*2))
        self.output = self.enterContext(patch.object(audio.ma, "PlaybackDevice"))
        self.mic = self.enterContext(patch.object(audio.ma, "CaptureDevice"))

    def tearDown(self):
        self.mic.assert_not_called()

    def test_default_check_neither_opens_output_nor_returns_metadata(self):
        result = music_check.check(self.cfg)
        times = result.pop("timings_ms")
        self.assertEqual(set(times), {"session", "list", "search", "download", "decode"})
        self.assertTrue(all(type(ms) is int and ms >= 0 for ms in times.values()))
        self.assertEqual(result, dict(found=True, searched=True, decoded=True, seconds=3, played=False))
        self.output.assert_not_called()
        self.client.search.assert_called_once_with(self.song.title)
        self.client.download.assert_called_once_with(self.song)

    def test_empty_or_malformed_library_never_starts_audio(self):
        self.client.random_songs.return_value = []
        self.assertFalse(music_check.check(self.cfg, True)["found"])
        self.client.download.assert_not_called()
        self.client.random_songs.return_value = [self.song]
        self.client.download.return_value = b"not audio"
        self.assertFalse(music_check.check(self.cfg, True)["decoded"])
        self.output.assert_not_called()

    def test_one_catalog_retry_does_not_repeat_media_or_output(self):
        self.client.random_songs.side_effect = [MusicTimeout("getRandomSongs"), [self.song]]
        with patch.object(music_check, "_preview", return_value=True) as output:
            result = music_check.check(self.cfg, True)
        self.assertTrue(result["retried"] and result["played"])
        self.assertEqual(result["retry_stage"], "list")
        output.assert_called_once()
        self.client.ping.assert_called_once()
        self.client.download.assert_called_once_with(self.song)

    def test_retry_duration_belongs_to_its_stage(self):
        self.client.search.side_effect = [MusicTimeout("search3"), [self.song]]
        times = [0, 1, 1, 3, 3, 8040, 8040, 8050, 8050, 8053]
        with patch.object(music_check, "perf_counter_ns", side_effect=[n*1_000_000 for n in times]):
            result = music_check.check(self.cfg)
        self.assertEqual(result["timings_ms"], dict(session=1, list=2, search=8037, download=10, decode=3))
        self.assertEqual(result["retry_stage"], "search")
        self.assertNotIn("private-title", str(result))
        self.client.download.assert_called_once_with(self.song)
        self.output.assert_not_called()

    def test_retry_budget_is_shared_between_catalog_reads(self):
        self.client.random_songs.side_effect = [MusicTimeout("getRandomSongs"), [self.song]]
        self.client.search.side_effect = MusicTimeout("search3")
        with self.assertRaisesRegex(MusicTimeout, "^搜索曲名超时$"):
            music_check.check(self.cfg, True)
        self.client.search.assert_called_once()
        self.client.download.assert_not_called()
        self.output.assert_not_called()

    def test_no_retry_for_session_or_stream_timeouts(self):
        self.client.ping.side_effect = MusicTimeout("ping")
        with self.assertRaisesRegex(MusicTimeout, "^验证音乐会话超时$"):
            music_check.check(self.cfg, True)
        self.client.ping.assert_called_once()
        self.client.ping.side_effect = None
        self.client.download.side_effect = MusicTimeout("stream")
        with self.assertRaisesRegex(MusicTimeout, "^读取歌曲音频超时$"):
            music_check.check(self.cfg, True)
        self.client.download.assert_called_once()
        self.output.assert_not_called()

    def test_no_late_retry_or_delayed_output(self):
        self.client.search.side_effect = MusicTimeout("search3")
        with patch.object(music_check, "monotonic", side_effect=[1, 16]):
            with self.assertRaises(MusicTimeout):
                music_check.check(self.cfg, True)
        self.client.search.assert_called_once()
        self.client.search.side_effect = None
        with patch.object(music_check, "monotonic", side_effect=[1, 57]):
            with self.assertRaisesRegex(MusicError, "已取消试听"):
                music_check.check(self.cfg, True)
        self.output.assert_not_called()

    def test_preview_bound_to_selected_device_and_gain(self):
        self.client.search.return_value = []
        self.client.download.return_value = audio.wav(b"\x10\x27" * (5 * 16000))
        self.output.return_value.__enter__.return_value.start.side_effect = self._consume
        with patch.object(audio, "devices", return_value={"speaker": {"test speaker": 42}}):
            result = music_check.check(self.cfg, True)
        self.assertTrue(result["played"])
        self.assertFalse(result["searched"])
        self.assertEqual(self.output.call_args.kwargs["device_id"], 42)
        self.assertEqual(self.cfg["volume"], 35)

    def _consume(self, feed):
        pcm = music_check._clip(self.client.download.return_value)
        expected = (np.frombuffer(pcm, dtype="<i2") * 0.1).astype("<i2")
        for index in range(150):
            frame = np.frombuffer(feed.send(960), dtype="<i2")
            self.assertGreater(frame.max(), 0)
            self.assertTrue(np.array_equal(frame, expected[1920*index:1920*(index+1)]))
        self.assertEqual(feed.send(960), bytes(3840))

    def test_disconnected_speaker_never_falls_back(self):
        with patch.object(audio, "devices", return_value={"speaker": {"another speaker": 42}}):
            with self.assertRaisesRegex(MusicError, "找不到"):
                music_check.check(self.cfg, True)
        self.output.assert_not_called()

    def test_preview_skips_quiet_lead_in_and_keeps_three_second_limit(self):
        sound = (np.sin(2 * np.pi * 440 * np.arange(16000) / 16000) * 12000).astype("<i2")
        self.client.download.return_value = audio.wav(bytes(16000 * 2 * 4) + sound.tobytes())
        chunks = []

        def consume(feed):
            for _ in range(151):
                chunks.append(feed.send(960))

        self.output.return_value.__enter__.return_value.start.side_effect = consume
        with patch.object(audio, "devices", return_value={"speaker": {"test speaker": 42}}):
            result = music_check.check(self.cfg, True)
        self.assertTrue(result["played"])
        self.assertEqual(result["seconds"], 3)
        self.assertTrue(np.any(np.frombuffer(b"".join(chunks[:-1]), "<i2")))
        self.assertEqual(chunks[-1], bytes(960 * 4))

    def test_never_plays_inaudible_intro_or_scans_past_twelve_seconds(self):
        with patch.object(audio, "devices", return_value={"speaker": {"test speaker": 42}}):
            for signal in (bytes(16000 * 2), b"\x08\x00" * 16000, bytes(13 * 16000 * 2) + b"\x10\x27" * 16000):
                self.client.download.return_value = audio.wav(signal)
                self.assertTrue(music_check.check(self.cfg)["decoded"])
                with self.assertRaisesRegex(MusicError, "音量过低"):
                    music_check.check(self.cfg, True)
        self.output.assert_not_called()

    def test_energy_check_counts_either_channel_after_gain_but_not_an_isolated_click(self):
        for channel in (0, 1):
            signal = np.zeros((audio.OUTPUT_RATE, 2), dtype="<i2")
            signal[0, channel] = 32000
            with self.assertRaises(MusicError):
                music_check._audible_clip(signal.tobytes(), 10)
            signal[:, channel] = 1000
            self.assertTrue(music_check._audible_clip(signal.tobytes(), 10))
            with self.assertRaises(MusicError):
                music_check._audible_clip(signal.tobytes(), 1)


class ToneTests(unittest.TestCase):
    def setUp(self):
        self.config = {"speaker": "USB", "volume": 35}
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(music_check, "_ALSA", self.root))
        self.enterContext(patch.object(audio, "devices", return_value={
            "speaker": {"USB": "plughw:CARD=TEST,DEV=1"}}))
        self.enterContext(patch.object(settings, "music", side_effect=AssertionError))
        self.enterContext(patch("socket.socket", side_effect=AssertionError))
        self.enterContext(patch.object(audio.ma, "CaptureDevice", side_effect=AssertionError))
        self.enterContext(patch.object(music_check, "sleep"))
        self.which = self.enterContext(patch.object(music_check.mixer.shutil, "which", return_value=None))
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.output = self.enterContext(patch.object(audio.ma, "PlaybackDevice"))
        self.start = self.output.return_value.__enter__.return_value.start
        self.start.side_effect = self.consume

    def consume(self, feed):
        blocks = [feed.send(n) for n in (127, 2048, 501, 2880) * 16]
        self.frames = np.frombuffer(b"".join(blocks), "<i2").reshape(-1, 2)

    def test_tone_device_gain_fades_and_callback_measurements(self):
        for level in (5, 35):
            self.config["volume"] = level
            result = music_check.tone(self.config)
            output = self.output.call_args.kwargs
            self.assertTrue(bytes(audio.ma.ffi.buffer(output["device_id"])).startswith(b"plughw:CARD=TEST,DEV=1\0"))
            self.assertEqual((output["sample_rate"], output["nchannels"]), (48000, 2))
            self.assertTrue(np.array_equal(self.frames[:, 0], self.frames[:, 1]))
            self.assertFalse(self.frames[:4800].any() or self.frames[33600:43200].any() or self.frames[72000:].any())
            peak = int(np.abs(self.frames).max())
            self.assertAlmostEqual(peak, 28000 * min(15, level) / 100, delta=2)
            for start in (4800, 43200):
                self.assertGreater(np.abs(self.frames[start:start + 28800]).max(), peak * 0.95)
                self.assertLess(np.abs(self.frames[start:start + 300]).max(), peak / 10)
                self.assertLess(np.abs(self.frames[start + 28500:start + 28800]).max(), peak / 10)
            self.assertEqual(result, dict(played=True, peak=peak, frames=int(np.count_nonzero(self.frames[:, 0])),
                                          pcm_active=False, hw_moved=False, mixer_mute=None, mixer_percent=None))
        self.run.assert_not_called()

    def test_local_speech_preview_caps_both_gain_and_length(self):
        source = audio.wav(np.tile(np.arange(-3000, 3000, dtype="<i2"), 20).tobytes())

        def consume(feed):
            self.frames = np.frombuffer(b"".join(feed.send(2400) for _ in range(100)), "<i2").reshape(-1, 2)

        self.start.side_effect = consume
        with patch("heybox.local.speak", return_value=source) as speak:
            for level, limit in ((85, 15), (85, 30), (85, 50), (5, 50)):
                self.config["volume"] = level
                report = music_check.tone(self.config, voice_limit=limit)
                self.assertTrue(report["played"])
                self.assertAlmostEqual(report["peak"], min(level, limit)*260, delta=2)
                self.assertEqual(speak.call_args.args, ("你好，我是小飞。现在测试音箱。",))
                self.assertTrue(np.array_equal(self.frames[:, 0], self.frames[:, 1]))
                self.assertFalse(self.frames[216000:].any())
                self.assertGreater(self.frames[36000:].max(), self.frames[:36000].max())
        self.run.assert_not_called()

    def test_local_speech_invalid_or_silent_sample_does_not_open_output(self):
        with patch("heybox.local.speak", return_value=audio.wav(bytes(8000))) as speak:
            for level in (True, 15.0, 45, 90):
                with self.assertRaises(MusicError):
                    music_check.tone(self.config, voice_limit=level)
            speak.assert_not_called()
            with self.assertRaises(MusicError):
                music_check.tone(self.config, voice_limit=15)
            speak.assert_called_once()
        self.output.assert_not_called()

    def test_zeroes_at_callback_do_not_report_success(self):
        original = audio.Player.playback

        def silent(player):
            feed = original(player)
            next(feed)
            frames = yield b""
            while True:
                frames = yield bytes(len(feed.send(frames)))

        with patch.object(audio.Player, "playback", silent):
            result = music_check.tone(self.config)
        self.assertFalse(result["played"])
        self.assertEqual((result["frames"], result["peak"]), (0, 0))

    def test_only_observe_selected_running_pcm_and_its_own_pointer(self):
        pcm = self.root / "TEST" / "pcm1p"
        status = pcm / "sub0" / "status"
        other = pcm / "sub1" / "status"
        status.parent.mkdir(parents=True)
        other.parent.mkdir()
        other.write_text("state: RUNNING\nowner_pid: 99999999\nhw_ptr: 12\n")
        status.write_text("state: PREPARED\nhw_ptr: 11\n")
        self.assertFalse(music_check.tone(self.config)["pcm_active"])
        status.write_text(f"state: RUNNING\nowner_pid: {os.getpid()}\nhw_ptr : 3000\n")
        report = music_check.tone(self.config)
        self.assertTrue(report["pcm_active"])
        pointers = {}
        music_check._observe(pcm, pointers, report)
        music_check._observe(pcm, pointers, report)
        self.assertFalse(report["hw_moved"])
        status.write_text("state: RUNNING\nhw_ptr: 5880\n")
        music_check._observe(pcm, pointers, report)
        self.assertTrue(report["hw_moved"])

    def test_read_only_playback_mixer_ignores_capture_and_other_controls(self):
        self.which.return_value = "/usr/bin/amixer"
        self.run.return_value.stdout = b"""Simple mixer control 'Mic',0
  Mono: Playback 0 [0%] [off]
Simple mixer control 'Speaker',0
  Front Left: Playback 0 [0%] [off]
  Front Right: Playback 32 [83%] [-8dB] [on]
  Front Left: Capture 8 [12%] [off]
"""
        result = music_check.tone(self.config)
        self.assertEqual(self.run.call_args.args[0], ["/usr/bin/amixer", "-c", "TEST", "scontents"])
        self.assertEqual(self.run.call_args.kwargs["timeout"], 1)
        self.assertEqual((result["mixer_mute"], result["mixer_percent"]), (False, 83))
        self.run.return_value.stdout = self.run.return_value.stdout.replace(b"[on]", b"[off]")
        self.assertTrue(music_check.tone(self.config)["mixer_mute"])
        for error in (PermissionError("private"), subprocess.TimeoutExpired("amixer", 1)):
            self.run.side_effect = error
            result = music_check.tone(self.config)
            self.assertEqual((result["mixer_mute"], result["mixer_percent"]), (None, None))
            self.assertTrue(result["played"])
            self.assertNotIn("private", str(result))

    def test_missing_or_unavailable_output_is_never_substituted(self):
        for speaker in ("", "not present"):
            with self.assertRaises(MusicError):
                music_check.tone(dict(self.config, speaker=speaker))
        self.output.assert_not_called()
        self.output.side_effect = OSError("private")
        with self.assertRaisesRegex(MusicError, "^无法打开试听音箱，请检查设备连接和占用情况$"):
            music_check.tone(self.config)
