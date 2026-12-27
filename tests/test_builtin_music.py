"""Music mode migrations, local-only binding and bounded diagnostics."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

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
        output.assert_called_once()
        self.client.ping.assert_called_once()
        self.client.download.assert_called_once_with(self.song)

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
        import numpy as np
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
