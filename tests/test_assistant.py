"""In-memory speaker tests. Hardware, wake model and remote services stay offline."""
from contextlib import ExitStack
import io
import queue
import unittest
from unittest.mock import Mock, call, patch
import wave

import numpy as np

from heybox import assistant, audio, harness, settings
from heybox.models import ModelError
from heybox.music import MusicError, Track


SILENCE = bytes(audio.FRAME * 2)


class RecorderTest(unittest.TestCase):
    def test_capture_reassembles_partial_frames_and_flushes(self):
        recorder = audio.Recorder()
        callback = recorder.capture()
        next(callback)
        data = audio.cue()[44:]
        callback.send(data[:31])
        callback.send(data[31:])
        self.assertEqual(recorder.frame(), data[:len(SILENCE)])
        self.assertEqual(recorder.frame(), data[len(SILENCE):2 * len(SILENCE)])
        callback.send(SILENCE)
        recorder.flush()
        self.assertFalse(recorder.pending)
        self.assertTrue(recorder.q.empty())
        with patch.object(recorder.q, "get", side_effect=queue.Empty):
            with self.assertRaises(audio.AudioError):
                recorder.frame()

    def test_real_vad_silence_times_out(self):
        recorder = audio.Recorder()
        recorder.frame = Mock(return_value=SILENCE)
        self.assertIsNone(recorder.utterance())
        self.assertEqual(recorder.frame.call_count, 250)

    def test_vad_preroll_endpoint_and_short_noise(self):
        recorder = audio.Recorder()
        recorder.frame = Mock(return_value=SILENCE)
        with patch.object(audio.webrtcvad, "Vad") as vad:
            detect = vad.return_value.is_speech
            detect.side_effect = [True] * 4 + [False] * 36
            self.assertIsNone(recorder.utterance())
            detect.side_effect = [False] * 24 + [True] * 10 + [False] * 36
            with wave.open(io.BytesIO(recorder.utterance())) as result:
                self.assertEqual((result.getnchannels(), result.getsampwidth(), result.getframerate()),
                                 (1, 2, 16000))
                # The first three voiced frames are already in the 15-frame lead-in.
                self.assertEqual(result.getnframes(), (15 + 7 + 36) * audio.FRAME)
            detect.side_effect = None
            detect.return_value = True
            with wave.open(io.BytesIO(recorder.utterance())) as result:
                self.assertEqual(result.getnframes(), 15 * audio.RATE)

    def test_only_selected_word_activates(self):
        with patch.object(audio.Path, "is_file", return_value=True), \
                patch.object(audio.Path, "read_text", return_value="n\nǐ\nh\nǎo\nx\niǎo\nf\nēi"), \
                patch.object(audio.sherpa_onnx, "KeywordSpotter") as spotter:
            engine = spotter.return_value
            engine.is_ready.return_value = True
            engine.get_result.side_effect = [settings.WORDS[-1], settings.WORDS[0]]
            wake = audio.Wake(settings.WORDS[0])
            self.assertFalse(wake.feed(SILENCE))
            self.assertTrue(wake.feed(SILENCE))
            self.assertEqual(engine.create_stream.call_count, 3)
            rate, samples = engine.create_stream.return_value.accept_waveform.call_args.args
            self.assertEqual(rate, 16000)
            np.testing.assert_array_equal(samples, np.zeros(audio.FRAME, dtype=np.float32))

    def test_missing_device_never_opens_hardware(self):
        with ExitStack() as stack, patch.object(audio, "devices", return_value={"speaker": {}}), \
                patch.object(audio.ma, "PlaybackDevice") as playback, \
                patch.object(audio.ma, "CaptureDevice") as capture:
            with self.assertRaises(audio.AudioError):
                audio.open_devices(stack, {"speaker": "absent"}, Mock(), Mock())
            playback.assert_not_called()
            capture.assert_not_called()


class PlayerTest(unittest.TestCase):
    def test_decoder_gain_pause_prompt_and_resume(self):
        # Drive the actual two-channel 48 kHz callback manually, using only a generated cue.
        reference, player = audio.Player(100), audio.Player(50)
        full, output = reference.playback(), player.playback()
        next(full)
        next(output)
        reference.play(audio.cue())
        player.play(audio.cue())

        def compare_chunk():
            original = np.frombuffer(full.send(480), dtype="<i2")
            rendered = np.frombuffer(output.send(480), dtype="<i2")
            self.assertEqual(rendered.shape, (960,))
            self.assertTrue(rendered.any())
            np.testing.assert_array_equal(rendered[::2], rendered[1::2])
            np.testing.assert_array_equal(rendered, (original * 0.5).astype("<i2"))

        compare_chunk()
        player.paused = True
        self.assertEqual(output.send(480), bytes(480 * 4))
        player.paused = False
        player.duck = True
        self.assertEqual(output.send(480), bytes(480 * 4))

        def drain_prompt(timeout):
            for _ in range(12):
                data = output.send(480)
                if player.done.is_set():
                    return True
                self.assertTrue(any(data))
            return False

        with patch.object(player.done, "wait", side_effect=drain_prompt):
            player.say(audio.cue(330))
        self.assertIsNone(player.prompt)
        player.duck = False
        compare_chunk()  # Background playback continues at the exact sample it paused on.
        for _ in range(12):
            output.send(480)
        self.assertIsNone(player.song)
        self.assertEqual(output.send(480), bytes(480 * 4))

    def test_bad_audio_and_output_timeout(self):
        player = audio.Player(35)
        with self.assertRaises(audio.AudioError):
            player.play(b"not a supported format")
        with patch.object(player.done, "wait", return_value=False):
            with self.assertRaises(audio.AudioError):
                player.say(audio.cue())
        self.assertIsNone(player.prompt)


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(assistant, "sleep"))
        self.models = self.enterContext(patch.object(settings, "models")).return_value
        self.music = self.enterContext(patch.object(settings, "music")).return_value
        self.config = dict(settings.DEFAULTS, dialog="model", music_username="stub")
        self.player = audio.Player(35)
        self.player.say = Mock()
        self.status = Mock()
        self.box = assistant.Assistant(self.config, self.player, self.status)
        self.recorder = Mock()
        self.recorder.utterance.return_value = audio.wav(SILENCE)
        self.music.search.return_value = [Track("1", "测试甲", "甲"), Track("2", "测试乙", "乙")]
        self.music.download.return_value = audio.cue()

    def test_intents(self):
        for phrase, result in [
            ("请帮我播放 测试甲。", ("play", "测试甲")),
            ("我想听测试乙", ("play", "测试乙")),
            ("暂停音乐！", ("pause", "")), ("继续播放", ("resume", "")),
            ("别放了", ("stop", "")), ("上一首", ("prev", "")), ("换一首", ("next", "")),
            ("如何暂停音乐？", ("chat", "如何暂停音乐？")),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(harness.intent(phrase), result)

    def test_local_commands_skip_chat_and_preserve_queue(self):
        self.box.execute("请播放测试")
        self.music.search.assert_called_once_with("测试")
        self.box.execute("暂停")
        self.assertTrue(self.player.paused)
        self.box.execute("继续")
        self.assertFalse(self.player.paused)
        self.box.execute("上一首")
        self.assertEqual(self.box.harness.index, 1)
        self.box.execute("下一首")
        self.assertEqual(self.box.harness.index, 0)
        a, b = self.music.search.return_value
        self.assertEqual(self.music.download.call_args_list, [call(a), call(b), call(a)])
        previous = self.player.song
        self.music.download.side_effect = MusicError("音桥离线")
        with self.assertRaises(MusicError):
            self.box.execute("切歌")
        self.assertIs(self.player.song, previous)
        self.assertEqual(self.box.harness.index, 0)
        self.music.search.return_value = []
        with self.assertRaises(MusicError):
            self.box.execute("播放找不到的曲目")
        self.assertIs(self.player.song, previous)
        self.box.execute("停止")
        self.assertIsNone(self.player.song)
        self.assertFalse(self.box.harness.tracks)
        with self.assertRaises(MusicError):
            self.box.execute("继续播放")
        self.models.reply.assert_not_called()
        self.models.speak.assert_not_called()

    def test_silence_errors_and_user_pause_survive_turn(self):
        self.box.execute("播放测试")
        self.box.execute("暂停")
        self.recorder.utterance.return_value = None
        self.assertTrue(self.box.turn(self.recorder))
        self.models.transcribe.assert_not_called()
        self.recorder.utterance.return_value = audio.wav(SILENCE)
        self.models.transcribe.side_effect = ModelError("识别失败")
        self.assertIn("识别失败", self.box.turn(self.recorder))
        self.assertFalse(self.player.duck)
        self.assertTrue(self.player.paused)
        self.assertEqual(self.recorder.flush.call_count, 2)  # Only at the end of each turn.
        self.models.reply.assert_not_called()

    def test_broken_output_does_not_retry_or_mask_failure(self):
        self.player.say.side_effect = audio.AudioError("音箱输出超时")
        self.assertEqual(self.box.turn(self.recorder), "音箱输出超时")
        self.player.say.assert_called_once()
        self.player.say.side_effect = [None, audio.AudioError("音箱输出超时")]
        self.models.transcribe.side_effect = ModelError("识别失败")
        self.assertEqual(self.box.turn(self.recorder), "识别失败")
        self.assertFalse(self.player.duck)

    def test_wake_then_chat_during_playback(self):
        self.config["duplex"] = False
        self.player.play(audio.cue())
        song = self.player.song
        self.models.transcribe.return_value = "什么是声波？"
        self.models.reply.return_value = "声波是机械波。"
        self.models.speak.return_value = audio.cue(500)
        self.recorder.frame.side_effect = [SILENCE, SILENCE, StopIteration]
        self.recorder.utterance.side_effect = lambda: audio.wav(SILENCE) if self.player.duck else None
        with patch.object(assistant, "Recorder", return_value=self.recorder), \
                patch.object(assistant, "Player", return_value=self.player), \
                patch.object(assistant, "open_devices"), patch.object(assistant, "Wake") as wake:
            wake.return_value.feed.side_effect = [False, True]
            with self.assertRaises(StopIteration):
                assistant.run(self.config, self.status)
        wake.return_value.reset.assert_called_once()
        self.models.transcribe.assert_called_once_with(audio.wav(SILENCE))
        self.models.reply.assert_called_once_with("什么是声波？")
        self.models.speak.assert_called_once_with("声波是机械波。")
        self.player.say.assert_called_with(self.models.speak.return_value)
        self.assertEqual(self.recorder.flush.call_count, 1)
        self.recorder.prime.assert_called_once_with(wake.return_value)
        self.assertIs(self.player.song, song)
        self.assertFalse(self.player.duck or self.player.paused)
        self.music.search.assert_not_called()
