"""Private pipe, cancellation, levels and routing using deterministic dummy PCM."""

import io
import os
import sys
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np

from heybox import local, mili, settings


def tone(frames=1200, level=500):
    return np.full(frames, level, dtype="<i2").tobytes()


STUB = """
import os, struct, sys, time
if os.environ.get("HEYSOUND_FAKE_SECRET"):
    sys.exit(2)
src, dst = sys.stdin.buffer, sys.stdout.buffer
dst.write(b"HB01"); dst.flush()
while True:
    header = src.read(4)
    if not header:
        break
    text = src.read(struct.unpack("<I", header)[0]).decode()
    if text == "hang":
        time.sleep(15)
    if text == "missing":
        break
    if text == "oversized":
        dst.write(struct.pack("<I", 100000000))
    elif text == "partial":
        dst.write(struct.pack("<I", 16) + b"a")
        dst.flush()
        break
    elif text == "odd":
        dst.write(struct.pack("<I", 3) + b"abc")
    elif text == "empty":
        dst.write(struct.pack("<I", 0))
    else:
        payload = struct.pack("<h", ord(text[0]) % 30000) * 600
        dst.write(struct.pack("<I", len(payload)) + payload)
    dst.flush()
"""


class PipeTest(unittest.TestCase):
    def setUp(self):
        self.worker = mili.Engine("luchuan", timeout=3)
        self.worker.command = [sys.executable, "-I", "-B", "-c", STUB]
        self.addCleanup(self.worker.close)

    def test_reuse_process_no_prompt_in_args_or_inherited_secret(self):
        with patch.dict(os.environ, HEYSOUND_FAKE_SECRET="local"):
            first = self.worker.request("样本一")
            child = self.worker.child
            second = self.worker.request("朗读")
        self.assertNotEqual(first, second)
        self.assertIs(child, self.worker.child)
        self.assertEqual((self.worker.calls, self.worker.restarts), (2, 1))
        self.assertNotIn("样本一", str(child.args))
        self.worker.close()
        self.assertIsNotNone(child.poll())
        self.assertTrue(child.stdin.closed and child.stdout.closed)

    def test_bad_frame_ends_only_current_child(self):
        for word in ("missing", "partial", "odd", "oversized", "empty"):
            with self.subTest(word=word), self.assertRaises((ValueError, EOFError)):
                self.worker.request(word)
            self.assertIsNone(self.worker.child)
            self.assertEqual(self.worker.request("A"), tone(600, 65))

    def test_bad_handshake(self):
        self.worker.command = [sys.executable, "-I", "-B", "-c", 'print("BADD")']
        with self.assertRaises(ValueError):
            self.worker.load()
        self.assertIsNone(self.worker.child)

    def test_idle_release_skips_live_pipe_and_reloads_when_needed(self):
        self.worker.request("A")
        child = self.worker.child
        self.worker.release_idle(self.worker._last_use + 119)
        self.assertIs(self.worker.child, child)
        with self.worker._turn():
            self.worker.release_idle(self.worker._last_use + 125)
            self.assertIs(self.worker.child, child)
        self.worker.release_idle(self.worker._last_use + 121)
        self.assertIsNone(self.worker.child)
        self.assertIsNotNone(child.poll())
        self.assertEqual(self.worker.request("C"), tone(600, 67))
        self.assertEqual(self.worker.restarts, 2)

    def test_deadline_drops_pipe_and_releases_waiter(self):
        self.worker.load()
        self.worker.timeout = 0.1
        with self.assertRaises(TimeoutError):
            self.worker.request("hang")
        self.assertIsNone(self.worker.child)
        self.worker.timeout = 3
        self.assertEqual(self.worker.request("B"), tone(600, 66))

    def test_invalid_input_does_not_launch(self):
        for bad in ("", "x" * 301):
            with self.assertRaises(ValueError):
                self.worker.request(bad)
        for bad in ("../../name", "unknown"):
            with self.assertRaises(ValueError):
                mili.Engine(bad)
        with self.assertRaises(ValueError):
            mili.Engine("luchuan", reader="../reader")
        self.assertEqual(self.worker.restarts, 0)

    def wait_for(self, n):
        deadline = monotonic() + 1.5
        while len(self.worker._order) < n and monotonic() < deadline:
            sleep(0.002)
        self.assertEqual(len(self.worker._order), n)

    def test_cancel_waiter_and_active_are_isolated(self):
        self.worker.load()
        pipe = self.worker.child
        active, pending = Event(), Event()
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(self.worker.request, "hang", active)
            self.wait_for(1)
            second = pool.submit(self.worker.request, "X", pending)
            self.wait_for(2)
            third = pool.submit(self.worker.request, "Z")
            self.wait_for(3)
            pending.set()
            with self.assertRaises(mili.Interrupted):
                second.result(1)
            self.assertIsNone(pipe.poll())
            active.set()
            with self.assertRaises(mili.Interrupted):
                first.result(1)
            self.assertEqual(third.result(2), tone(600, 90))
        self.assertIsNotNone(pipe.poll())
        self.assertEqual(self.worker.restarts, 2)
        self.assertFalse(self.worker._order)

    def test_queued_timeouts_do_not_kill_a_live_process(self):
        self.worker.load()
        child = self.worker.child
        with self.worker._turn():
            self.worker.timeout = 0.05
            with self.assertRaises(TimeoutError):
                self.worker.request("busy")
            self.assertIsNone(child.poll())
        self.assertEqual(self.worker.request("Z"), tone(600, 90))

    def test_missing_model_and_runtime_are_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = mili.Engine("luchuan", root=Path(temp), tuned=True)
            self.assertFalse(engine.available())
            for file in engine.command[:3]:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"fixture")
            self.assertFalse(engine.available())
            engine.command[0].chmod(0o700)
            self.assertTrue(engine.available())
            engine.command[2].unlink()
            self.assertFalse(engine.available())


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.old = self.enterContext(patch.object(local, "_generate", return_value=b"old"))
        self.worker = self.enterContext(patch.object(mili, "worker"))
        self.worker.request.return_value = tone()
        self.model = settings.models(dict(settings.DEFAULTS, local_voice="luchuan"))
        self.cancel = Event()

    def test_switch_releases_loaded_engine_and_keeps_lazy_fallback(self):
        local.release_vits()
        self.addCleanup(local.release_vits)
        with (
            patch.object(local, "files", return_value=["x"] * 6),
            patch.object(local.sherpa, "OfflineTts") as create,
        ):
            local.synthesizer()
            local.synthesizer()
            create.assert_called_once()
            local.release_vits()
            self.assertEqual(local.synthesizer.cache_info().currsize, 0)
            local.synthesizer()
            self.assertEqual(create.call_count, 2)

    def test_unchanged_defaults_and_old_config(self):
        cfg = dict(settings.DEFAULTS)
        cfg.pop("local_voice")
        original = settings.models(cfg)
        self.assertEqual(original.speak("早上好"), b"old")
        self.assertEqual(local.speak("声学参考"), b"old")
        self.worker.request.assert_not_called()

    def test_idle_cleanup_respects_busy_primary_and_shorter_backup_retention(self):
        with patch.object(local, "synthesizer") as engine, patch.object(local, "_vits_used", 100), \
                patch.object(local, "monotonic", return_value=135) as clock:
            engine.cache_info.return_value.currsize = 1
            local.release_idle("vits")
            with local._tts_lock:
                local.release_idle("luchuan")
            engine.cache_clear.assert_not_called()
            local.release_idle("luchuan")
            engine.cache_clear.assert_called_once_with()
            clock.return_value = 400
            local.release_idle("vits")
            self.assertEqual(engine.cache_clear.call_count, 2)

    def test_missing_worker_only_retries_on_next_answer(self):
        for exc in (FileNotFoundError(), PermissionError()):
            self.worker.request.side_effect = [exc, tone()]
            cancel = Event()
            stream = self.model.speak_stream
            self.assertEqual(list(stream("第一句。第二句。", cancel=cancel)), [b"old", b"old"])
            self.assertEqual(list(stream("第三句。", cancel=cancel)), [b"old"])
            self.assertTrue(self.model.speak("下一轮。").startswith(b"RIFF"))

    def test_silent_check_does_not_open_devices_read_settings_or_substitute_voice(self):
        from heybox import music_check
        from heybox.music import MusicError
        with patch.object(music_check, "_play") as play, patch.object(music_check, "_output") as output, \
                patch.object(settings, "load") as load:
            self.worker.request.return_value = tone(48000)
            result = music_check.check_synthesis("luchuan")
            self.assertEqual((result["voice"], result["rate"], result["duration_ms"]), ("luchuan", 24000, 2000))
            self.worker.request.side_effect = OSError()
            with self.assertRaises(MusicError):
                music_check.check_synthesis("luchuan")
            self.old.assert_not_called()
            play.assert_not_called()
            output.assert_not_called()
            load.assert_not_called()

    def test_same_engine_for_duplex_and_compatibility(self):
        text = "明早7:05出发。"
        wavefile = self.model.speak(text)
        with wave.open(io.BytesIO(wavefile)) as f:
            self.assertEqual(f.getparams()[:3], (1, 2, 24000))
            self.assertEqual(f.readframes(f.getnframes()), tone())
        self.assertEqual(list(self.model.speak_stream(text, cancel=self.cancel)), [wavefile])
        self.old.assert_not_called()

    def test_original_text_reaches_backup_exactly_once_for_current_phrase(self):
        self.worker.request.side_effect = [tone(), EOFError(), tone()]
        packets = list(self.model.speak_stream("第一句。尾号3072。结束。", cancel=self.cancel))
        self.assertEqual(len(packets), 3)
        self.assertEqual(packets[1], b"old")
        self.assertEqual(packets[0], packets[2])
        self.old.assert_called_once_with("尾号3072。", self.cancel)

    def test_only_one_timeout_per_answer_then_retry_on_the_next_turn(self):
        self.worker.request.side_effect = [TimeoutError(), tone()]
        packets = list(self.model.speak_stream("第一句。第二句。第三句。", cancel=self.cancel))
        self.assertEqual(packets, [b"old"] * 3)
        self.assertEqual(self.worker.request.call_count, 1)
        self.assertEqual(self.old.call_count, 3)
        self.assertTrue(self.model.speak("下一轮。").startswith(b"RIFF"))
        self.assertEqual(self.worker.request.call_count, 2)

    def test_timeout_spans_sse_sentences_without_affecting_another_turn(self):
        self.worker.request.side_effect = [TimeoutError(), tone()]
        stream = self.model.speak_stream
        self.assertEqual(list(stream("第一句。", cancel=self.cancel)), [b"old"])
        self.assertTrue(next(stream("另一个请求。", cancel=Event())).startswith(b"RIFF"))
        self.assertEqual(list(stream("下一段。", cancel=self.cancel)), [b"old"])
        self.assertEqual(self.worker.request.call_count, 2)
        self.assertEqual(self.model.local_voice, "luchuan")

    def test_explicit_audition_must_not_play_a_substitute(self):
        from heybox import music_check
        from heybox.music import MusicError

        self.worker.request.side_effect = FileNotFoundError()
        with self.assertRaisesRegex(MusicError, "陆川合成失败"):
            music_check._voice_sample("luchuan")
        self.old.assert_not_called()

    def test_stop_never_retries_as_vits_even_on_an_io_error(self):
        def fail(*_):
            self.cancel.set()
            raise OSError

        self.worker.request.side_effect = fail
        self.assertFalse(list(self.model.speak_stream("别再读了。第二句。", cancel=self.cancel)))
        self.old.assert_not_called()
        self.assertEqual(self.worker.request.call_count, 1)

    def test_cancel_before_or_during_synthesis_does_not_leak_pcm(self):
        self.cancel.set()
        self.assertFalse(list(self.model.speak_stream("早上好。", cancel=self.cancel)))
        self.worker.request.assert_not_called()

        def answer(*_):
            self.cancel.set()
            return tone()

        self.cancel.clear()
        self.worker.request.side_effect = answer
        self.assertFalse(list(self.model.speak_stream("早上好。", cancel=self.cancel)))
        self.old.assert_not_called()

    def test_bad_or_silent_candidate_uses_local_only(self):
        self.worker.request.side_effect = [b"", bytes(1200), OSError(), TimeoutError(), ValueError()]
        with patch("heybox.models.Endpoint.post") as post:
            for _ in range(5):
                self.assertEqual(self.model.speak("请听。"), b"old")
            post.assert_not_called()
        self.assertEqual(self.old.call_count, 5)

    def test_remote_provider_receives_its_own_voice(self):
        import json

        remote = settings.models(
            dict(settings.DEFAULTS, local_tts=False, local_voice="luchuan", voice="other")
        )
        response = b"RIFF" + bytes(4) + b"WAVE" + bytes(50)
        with patch("heybox.models.Endpoint.post", return_value=response) as post:
            self.assertEqual(remote.speak("早上好"), response)
            self.assertEqual(json.loads(post.call_args.args[2])["voice"], "other")
        self.worker.request.assert_not_called()
        self.old.assert_not_called()


class ConditioningTest(unittest.TestCase):
    def test_negative_full_scale_peak_and_very_late_voice(self):
        late = bytes(600 * 240) + tone(2400)
        self.assertEqual(mili.adjust(late), late[60 * 240:])
        samples = np.full(50000, 300, dtype="<i2")
        samples[99] = -32768
        adjusted = np.frombuffer(mili.adjust(samples.tobytes()), dtype="<i2")
        self.assertGreaterEqual(int(adjusted.min()), -10500)

    def test_id_and_time_context(self):
        for old, new in [
            ("尾号是0012。", "尾号是零零一二。"),
            ("还有2小时。", "还有两小时。"),
            ("剩余12小时。", "剩余12小时。"),
            ("气温为-3.5℃。", "气温为-3.5℃。"),
            ("第2天是12月。", "第2天是12月。"),
            ("第2小时和第 2小时。", "第2小时和第 2小时。"),
            ("还有1.2小时。", "还有1.2小时。"),
            ("在fnOS上打开 fnMusic。", "在飞牛系统上打开 飞牛音乐。"),
            ("fnMusic.net/audio", "fnMusic.net/audio"),
            ("test_fnOS", "test_fnOS"),
            ("name@fnos.com", "name@fnos.com"),
            ("取件码 345", "取件码 三四五"),
            ("尾号1234567890123", "尾号1234567890123"),
        ]:
            self.assertEqual(mili.prepare(old), new)

    def test_leading_silence_is_bounded_and_inner_silence_preserved(self):
        body = tone(1200) + bytes(4800) + tone(1200)
        self.assertEqual(mili.adjust(bytes(4800) + body), bytes(2160) + body)
        self.assertEqual(mili.adjust(bytes(30000) + body), bytes(15600) + body)
        self.assertEqual(mili.adjust(body), body)

    def test_loud_input_limited_and_no_signal_rejected(self):
        with self.assertRaises(ValueError):
            mili.adjust(bytes(960))
        loud = np.frombuffer(mili.adjust(tone(12000, 19000)), "<i2").astype(float)
        self.assertLessEqual(np.mean(loud * loud) ** 0.5, 1350)
        impulse = np.zeros(12000, dtype="<i2")
        impulse[0] = -32768
        a = np.frombuffer(mili.adjust(impulse.tobytes()), "<i2").astype(float)
        self.assertLessEqual(np.abs(a).max(), 10500)
