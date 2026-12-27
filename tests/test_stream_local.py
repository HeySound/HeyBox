"""Deterministic tests without weights, a sound card or a network connection."""
import io
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from heybox import local
from heybox.audio import RATE, wav
from heybox.models import ModelError


class StreamingRecognizerTest(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()
        self.model = Mock()
        self.stream = self.model.create_stream.return_value
        self.model.is_ready.side_effect = lambda stream: (
            stream.accept_waveform.call_count > self.model.decode_stream.call_count)
        self.engine = self.enterContext(patch.object(local, "recognizer", return_value=self.model))

    def test_decodes_before_next_frame_and_flushes_once(self):
        updates = []
        self.model.get_result.side_effect = ["天气", "天气", "天气真", "天气真好"]

        def frames():
            yield b"\x00\x80" * 320
            self.assertEqual(updates, ["天气"])
            yield bytes(640)
            self.assertEqual(updates, ["天气"])
            yield bytes(640)
            self.assertEqual(updates, ["天气", "天气真"])
            self.stream.input_finished.assert_not_called()

        text = local.transcribe_stream(frames(), cancel=self.cancel, on_partial=updates.append)
        self.assertEqual(text, "天气真好")
        self.assertEqual(updates, ["天气", "天气真"])
        calls = self.stream.accept_waveform.call_args_list
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0].args[0], RATE)
        np.testing.assert_array_equal(calls[0].args[1], np.full(320, -1, np.float32))
        np.testing.assert_array_equal(calls[-1].args[1], np.zeros(9600, np.float32))
        self.stream.input_finished.assert_called_once_with()

    def test_cancel_from_partial_does_not_consume_more_audio_or_commit(self):
        def frames():
            yield bytes(640)
            self.fail("read past cancellation")

        self.model.get_result.return_value = "播放"
        result = local.transcribe_stream(frames(), cancel=self.cancel, on_partial=lambda _: self.cancel.set())
        self.assertEqual(result, "")
        self.stream.input_finished.assert_not_called()

    def test_pre_cancelled_stream_does_not_load_model(self):
        self.cancel.set()
        self.assertEqual(local.transcribe_stream([bytes(640)], cancel=self.cancel), "")
        self.engine.assert_not_called()

    def test_cancel_during_load_does_not_start_decoding(self):
        self.engine.side_effect = lambda: self.cancel.set() or self.model
        self.assertEqual(local.transcribe_stream([bytes(640)], cancel=self.cancel), "")
        self.model.create_stream.assert_not_called()

    def test_cancel_during_result_retrieval_discards_late_text(self):
        self.model.get_result.side_effect = lambda stream: self.cancel.set() or "暂停音乐"
        for callback in (None, Mock()):
            self.cancel.clear()
            result = local.transcribe_stream([bytes(640)], cancel=self.cancel, on_partial=callback)
            self.assertEqual(result, "")
            if callback:
                callback.assert_not_called()

    def test_cancel_while_waiting_for_input_skips_tail(self):
        def frames():
            yield bytes(640)
            self.cancel.set()

        self.assertEqual(local.transcribe_stream(frames(), cancel=self.cancel), "")
        self.stream.input_finished.assert_not_called()

    def test_malformed_audio_and_no_speech(self):
        with self.assertRaisesRegex(ModelError, "PCM16"):
            local.transcribe_stream([b"x"], cancel=self.cancel)
        self.model.get_result.return_value = " "
        with self.assertRaisesRegex(ModelError, "没有识别"):
            local.transcribe_stream([bytes(640)], cancel=self.cancel)

    def test_old_wav_api(self):
        self.model.get_result.return_value = " 你好 "
        self.assertEqual(local.transcribe(wav(bytes(640))), "你好")
        with self.assertRaisesRegex(ModelError, "16 kHz"):
            local.transcribe(wav(bytes(640), 8000))


class PhraseTtsTest(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()
        self.engine = self.enterContext(patch.object(local, "synthesizer"))
        self.generate = self.engine.return_value.generate
        self.generate.return_value = SimpleNamespace(
            samples=np.array([0.25, -0.5, 0], dtype=np.float32), sample_rate=8000)

    def test_phrases_are_lazy_and_each_is_a_wav(self):
        def chunks():
            yield "现在是"
            yield "12:30。"
            self.assertEqual(self.generate.call_count, 1)
            yield "温度约为23.5度。"

        sounds = local.speak_stream(chunks(), cancel=self.cancel)
        self.generate.assert_not_called()
        for expected in ("现在是12:30。", "温度约为23.5度。"):
            with wave.open(io.BytesIO(next(sounds))) as src:
                self.assertEqual(src.getparams()[:4], (1, 2, 8000, 3))
                self.assertTrue(any(src.readframes(3)))
            self.generate.assert_called_with(expected, sid=21)
        self.assertEqual(list(sounds), [])

    def test_cap_and_punctuation(self):
        list(local.speak_stream("这里是一个短句，" + "中" * 500, cancel=self.cancel))
        phrases = [c.args[0] for c in self.generate.call_args_list]
        self.assertEqual(phrases[0], "这里是一个短句，")
        self.assertLessEqual(max(map(len, phrases)), 32)
        self.assertEqual("".join(phrases), ("这里是一个短句，" + "中" * 500)[:300])

    def test_cancel_between_phrases(self):
        def text():
            yield "第一句。"
            self.fail("consumed text after cancellation")

        waves = local.speak_stream(text(), cancel=self.cancel)
        self.assertTrue(next(waves))
        self.cancel.set()
        self.assertEqual(list(waves), [])
        self.generate.assert_called_once_with("第一句。", sid=21)

    def test_cancel_during_native_call_discards_late_audio(self):
        def stop(*args, **kwargs):
            self.cancel.set()
            return self.generate.return_value

        self.generate.side_effect = stop
        self.assertEqual(list(local.speak_stream("第一句。第二句。", cancel=self.cancel)), [])
        self.assertEqual(self.generate.call_count, 1)

    def test_cancel_during_load_does_not_start_generating(self):
        self.engine.side_effect = lambda: self.cancel.set() or self.engine.return_value
        self.assertEqual(list(local.speak_stream("第一句。", cancel=self.cancel)), [])
        self.generate.assert_not_called()

    def test_cancelled_or_unreadable_input_does_not_load_model(self):
        self.assertEqual(list(local.speak_stream("？！…", cancel=self.cancel)), [])
        self.cancel.set()
        self.assertEqual(list(local.speak_stream("你好。", cancel=self.cancel)), [])
        self.engine.assert_not_called()

    def test_empty_generation_is_an_error(self):
        self.generate.return_value.samples = []
        with self.assertRaises(ModelError):
            next(local.speak_stream("你好。", cancel=self.cancel))

    def test_old_wav_api_generates_one_file(self):
        self.assertTrue(local.speak("第一句。第二句。").startswith(b"RIFF"))
        self.generate.assert_called_once_with("第一句。第二句。", sid=21)
