"""Protect boundaries between wake, command, remote ASR, and later turns."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from heybox import assistant, audio, harness, settings, skills, weather
from heybox.turns import Turn, valid_turn


ZERO = bytes(640)


class JoinedTest(unittest.TestCase):
    def setUp(self):
        self.rec = audio.Recorder()

    def wake(self, keep):
        self.enterContext(patch.object(audio.Path, "is_file", return_value=True))
        self.enterContext(patch.object(audio, "compile_words", return_value="test"))
        self.engine = self.enterContext(patch.object(audio.sherpa_onnx, "KeywordSpotter")).return_value
        return audio.Wake(settings.WORDS, keep_tail=keep, boost=True)

    def test_segment_reset_and_one_time_transfer(self):
        wake = self.wake(True)
        frames = [bytes([i]) * 640 for i in range(1, 137)]
        self.engine.is_ready.return_value = False
        for f in frames[:-1]:
            self.assertFalse(wake.feed(f))
        self.assertEqual(len(wake._recent), 24)
        self.engine.is_ready.return_value = True
        native = self.engine.keyword_spotter.get_result
        native.return_value = SimpleNamespace(keyword="你好小飞", timestamps=[.52, .80])
        self.assertTrue(wake.feed(frames[-1]))
        native.assert_called_once()
        # 2720 ms received. Last token at 800 ms after one 1600 ms reset,
        # plus a 120 ms guard for the strong vowel. Keep 200 ms of unboosted PCM.
        self.assertEqual(wake.take_tail(), tuple(frames[-10:]))
        self.assertEqual(wake.take_tail(), ())
        self.assertFalse(wake._recent)

    def test_quiet_onset_keeps_the_leading_consonant(self):
        wake = self.wake(True)
        wake._ticks = 20
        frames = [ZERO] * 4 + [bytes([4, 0]) * 320] + [bytes([3]) * 640] * 15
        wake._recent.extend(frames)
        self.assertEqual(wake._command_tail([0.0]), tuple(frames[4:]))

    def test_rising_syllable_keeps_more_context_than_fading_wake(self):
        wake = self.wake(True)
        wake._ticks = 20
        for onset, keep in (([700, 800, 1000], 15), ([1000, 800, 700], 14)):
            frames = [np.full(320, level, "<i2").tobytes()
                      for level in [700]*4 + onset + [400]*13]
            wake._recent.clear()
            wake._recent.extend(frames)
            self.assertEqual(wake._command_tail([0.0]), tuple(frames[-keep:]))

    def test_missing_or_impossible_alignment_drops_history(self):
        wake = self.wake(True)
        wake._recent.append(ZERO)
        for timestamps in ([], [-1], [float("nan")], [1e9]):
            self.assertFalse(wake._command_tail(timestamps))

    def test_external_asr_does_not_retain_idle_audio(self):
        wake = self.wake(False)
        self.engine.is_ready.return_value = True
        self.engine.get_result.return_value = "你好小飞"
        self.assertTrue(wake.feed(ZERO))
        self.assertFalse(wake.take_tail())
        self.assertEqual(wake._recent.maxlen, 0)
        player = Mock()
        box = assistant.Assistant(dict(settings.DEFAULTS, local_asr=False), player, Mock())
        self.rec.q.put(ZERO)
        with patch.object(assistant, "sleep"):
            box.listen(self.rec)
        self.assertTrue(self.rec.q.empty())
        player.say.assert_called_once()

    def test_cue_does_not_discard_queued_command(self):
        player = Mock()
        self.rec.prime(SimpleNamespace(take_tail=lambda: (ZERO,) * 12))
        player.say.side_effect = lambda _: self.rec.q.put(bytes([3]) * 640)
        box = assistant.Assistant(settings.DEFAULTS, player, Mock())
        box.listen(self.rec)
        self.assertEqual(self.rec.frame(), bytes([3]) * 640)
        self.rec.flush()
        self.assertIsNone(self.rec._prefix)

    def test_delayed_cue_alone_does_not_start_a_command(self):
        for delay, offset in ((0, 0), (2, 64), (6, 384), (8, 512)):
            pulse = bytes(offset) + audio.cue()[44:]
            frames = [ZERO]*delay + [pulse[i:i+640].ljust(640, b"\0") for i in range(0, len(pulse), 640)]
            self.rec.frame = Mock(side_effect=frames + [ZERO]*260)
            self.rec.prime(SimpleNamespace(take_tail=lambda: (ZERO,) * 10))
            self.assertTrue(self.rec.need_cue())
            self.assertFalse(bool(self.rec.utterance()))
            self.assertEqual(self.rec.frame.call_count, 250)

    def test_quiet_then_command_drops_old_prefix(self):
        self.rec.prime(SimpleNamespace(take_tail=lambda: (bytes([1])*640,) * 24))
        self.rec.frame = Mock(return_value=ZERO)
        with patch.object(audio.webrtcvad, "Vad") as vad:
            vad.return_value.is_speech.side_effect = [False]*18 + [True]*10 + [False]*36
            result = list(self.rec.speech_frames())
        self.assertTrue(result)
        self.assertFalse(any(any(f) for f in result))
        self.assertEqual(self.rec.prefix_ms, 0)

    def test_pending_noise_does_not_end_the_wait_or_reuse_the_wake(self):
        self.rec.prime(SimpleNamespace(take_tail=lambda: (bytes([1]) * 640,) * 24))
        self.rec.frame = Mock(return_value=ZERO)
        with patch.object(audio.webrtcvad, "Vad") as vad:
            vad.return_value.is_speech.side_effect = [True]*4 + [False]*50 + [True]*10 + [False]*36
            frames = list(self.rec.speech_frames())
        self.assertTrue(frames)
        self.assertFalse(any(any(f) for f in frames))
        self.assertEqual(self.rec.prefix_ms, 0)

    def test_warm_up_caches_only_the_local_recognizer(self):
        with patch("heybox.local.recognizer") as prepare:
            settings.models(dict(settings.DEFAULTS, local_asr=False)).prepare_asr()
            prepare.assert_not_called()
            settings.models(dict(settings.DEFAULTS, local_asr=True)).prepare_asr()
            prepare.assert_called_once_with()

    def test_prefix_needs_live_speech_and_never_overflows_queue(self):
        self.rec.prime(SimpleNamespace(take_tail=lambda: (bytes([5])*640,)*24))
        self.rec.frame = Mock(return_value=ZERO)
        self.assertIsNone(self.rec.utterance())
        self.rec.prime(SimpleNamespace(take_tail=lambda: (bytes([5])*640,)*24))
        with patch.object(audio.webrtcvad, "Vad") as vad:
            vad.return_value.is_speech.return_value = True
            frames = list(self.rec.speech_frames())
        self.assertEqual(len(frames), audio.MAX_FRAMES)
        self.assertEqual(self.rec.prefix_ms, 480)
        self.assertEqual(frames[8:32], [bytes([5])*640]*24)

    def test_fast_command_only_counts_prior_speech_across_an_unbroken_boundary(self):
        for gap, expected in ((0, True), (1, False)):
            self.rec.prime(SimpleNamespace(take_tail=lambda: (bytes([5]) * 640,) * 12))
            self.rec.frame = Mock(return_value=ZERO)
            with patch.object(audio.webrtcvad, "Vad") as vad:
                vad.return_value.is_speech.side_effect = [True]*5 + [False]*gap + [True]*3 + [False]*260
                self.assertFalse(self.rec.need_cue())
                self.assertEqual(bool(self.rec.utterance()), expected)
                self.assertEqual(self.rec._voiced_tail, 0)

    def test_mixed_voice_is_not_treated_as_a_cue(self):
        t = np.arange(audio.FRAME) / audio.RATE
        wave = np.sin(2*np.pi*860*t)
        self.assertTrue(audio._cue_only((wave * 4300).astype("<i2").tobytes()))
        mixed = wave + np.cos(2*np.pi*220*t)
        self.assertFalse(audio._cue_only((mixed * 4300).astype("<i2").tobytes()))

    def test_commands_are_specific(self):
        for command in ("查询时间", "帮我查一下现在的时间", "查时间"):
            self.assertIn("点", skills.answer(command, player=None, mode="model", music_ready=True))
        self.assertIsNone(skills.answer("查询时间复杂度", player=None, mode="model", music_ready=True))
        self.assertEqual(weather.parse("天天气怎么样"), weather.parse("天气怎么样"))
        for command in ("播放音乐", "播放点音乐", "播放歌曲", "放一首歌"):
            self.assertEqual(harness.intent(command), ("random", ""))
        self.assertEqual(harness.intent("下一首歌"), ("next", ""))
        for phrase in ("音乐", "不要播放音乐", "为什么不播放音乐", "如果播放音乐该怎么办"):
            self.assertEqual(harness.intent(phrase)[0], "chat")

    def test_turn_report_is_numeric_and_categorical(self):
        send = Mock()
        with patch("heybox.turns.monotonic", side_effect=[10, 11, 11.03, 11.9]):
            turn = Turn()
            turn.captured(SimpleNamespace(prefix_ms=280))
            turn.recognized()
            turn.send(send, "已处理")
        state, data = send.call_args.args
        self.assertEqual(state, "本轮统计")
        self.assertTrue(valid_turn(data))
        self.assertEqual((data["capture_ms"], data["finish_ms"], data["total_ms"]), (1000, 30, 1900))
        for bad in (dict(text="private"), dict(route="private"), dict(result=[]),
                    dict(total_ms=True), dict(prefix_ms=600), dict(finish_ms=999)):
            self.assertFalse(valid_turn({**data, **bad}))
