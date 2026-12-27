"""Speech routing and real PCM decoding in memory. Never open a device or a network."""
import unittest
from threading import Event
from unittest.mock import Mock, call, patch

import numpy as np

from heybox import assistant, audio, harness, settings
from heybox.models import ModelError


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.models = self.enterContext(patch.object(settings, "models")).return_value
        self.music = self.enterContext(patch.object(settings, "music")).return_value
        self.agent = self.enterContext(patch.object(settings, "OpenClaw")).return_value
        self.clock = self.enterContext(patch.object(harness, "monotonic", return_value=100))
        self.enterContext(patch.object(assistant, "sleep"))
        self.models.reply.return_value = "这是回答"
        self.models.speak.return_value = audio.cue(550)
        self.music.search.return_value = ["track"]
        self.music.download.return_value = audio.cue(440)
        self.player = audio.Player(35)
        self.output = self.player.playback()
        next(self.output)
        self.addCleanup(self.output.close)

    def speaker(self, mode):
        config = {**settings.DEFAULTS, "dialog": mode, "music_username": "stub"}
        return assistant.Assistant(config, self.player, Mock())

    def test_question_with_ambiguous_play_prefix_stays_out_of_music_search(self):
        speaker = self.speaker("model").harness
        for question in ("放一下手机会缓解眼疲劳吗", "请放一下手机会怎么样？"):
            self.assertEqual(speaker.handle(question), "这是回答")
            self.models.reply.assert_called_with(question)
        self.music.search.assert_not_called()
        self.assertEqual(harness.intent("放一下测试歌曲"), ("play", "测试歌曲"))

    def test_streaming_still_prioritizes_local_actions(self):
        box = self.speaker("model").harness
        cancel = Event()
        box.handle("音乐静音", cancel=cancel, stream=True)
        self.assertEqual(self.player.music_level(), "已静音")
        self.models.reply_stream.assert_not_called()
        question = "为什么天空是蓝色的"
        self.models.reply_stream.return_value = iter(["清晨。", "傍晚。"])
        self.assertEqual(list(box.handle(question, stream=True, cancel=cancel)), ["清晨。", "傍晚。"])
        self.models.reply_stream.assert_called_once_with(question, cancel=cancel)
        self.models.reply.assert_not_called()
        cancel.set()
        box.handle("取消静音", cancel=cancel, stream=True)
        self.assertEqual(self.player.music_level(), "已静音")

    def test_interrupted_music_search_does_not_replace_queue(self):
        box = self.speaker("model").harness
        token = Event()
        box.tracks = ["old"]
        self.music.search.side_effect = lambda _: token.set() or ["late"]
        box.handle("播放测试歌曲", cancel=token, stream=True)
        self.assertEqual(box.tracks, ["old"])
        self.music.download.assert_not_called()

    def test_music_gain_mute_and_pause_keep_decoder_position(self):
        speaker = self.speaker("off")
        speaker.execute("播放测试歌曲")
        reference = audio.Player(100)
        reference.play(self.music.download.return_value)
        full = reference.playback()
        next(full)
        self.addCleanup(full.close)

        def compare(gain):
            original = np.frombuffer(full.send(480), dtype="<i2")
            self.assertTrue(original.any())
            self.assertEqual(self.output.send(480), (original * gain).astype("<i2").tobytes())

        compare(.35)
        speaker.execute("声音小一点")
        compare(.25)
        speaker.execute("音乐静音")
        compare(0)
        speaker.execute("暂停音乐")
        speaker.execute("取消静音")
        self.assertTrue(self.player.paused)
        self.assertEqual(self.output.send(480), bytes(480 * 4))
        speaker.execute("继续播放")
        compare(.25)
        speaker.execute("音量调到百分之四十")
        compare(.4)
        speaker.execute("停止音乐")
        self.assertIsNone(self.player.song)
        self.models.reply.assert_not_called()
        self.models.speak.assert_not_called()
        self.agent.reply.assert_not_called()

    def test_muted_music_still_allows_wake_cue_and_spoken_answer(self):
        speaker = self.speaker("off")
        speaker.execute("播放测试歌曲")
        speaker.execute("静音")
        recorder = Mock()
        recorder.utterance.return_value = audio.cue(660)
        self.models.transcribe.return_value = "当前音量"
        prompts = []

        def drain(timeout):
            self.assertTrue(self.player.duck)
            blocks = []
            for _ in range(16):
                blocks.append(self.output.send(480))
                if self.player.done.is_set():
                    prompts.append(b"".join(blocks))
                    return True
            self.fail("Prompt did not finish")

        with patch.object(self.player.done, "wait", side_effect=drain):
            self.assertEqual(speaker.turn(recorder), "")
        self.models.speak.assert_called_once_with("音乐已静音。")
        self.assertEqual(len(prompts), 2)
        for rendered, source in zip(prompts, (audio.cue(), self.models.speak.return_value)):
            baseline = audio.Player(35)
            baseline.play(source)
            stream = baseline.playback()
            next(stream)
            expected = b"".join(stream.send(480) for _ in range(len(rendered) // (480 * 4)))
            stream.close()
            self.assertTrue(any(rendered))
            self.assertEqual(rendered, expected)
        self.assertFalse(self.player.duck)
        self.assertIsNotNone(self.player.song)
        self.assertEqual(self.output.send(480), bytes(480 * 4))

    def test_volume_followup_refreshes_and_expires_at_thirty_seconds(self):
        handle = self.speaker("model").harness.handle
        handle("音量调大")
        self.clock.return_value = 129.99
        handle("再小一点")
        self.assertEqual(self.player.music_level(), "35%")
        self.clock.return_value = 130
        handle("再大点")
        self.assertEqual(self.player.music_level(), "45%")
        self.models.reply.assert_not_called()
        self.clock.return_value = 160
        handle("再小一点")
        self.models.reply.assert_called_once_with("再小一点")
        self.assertEqual(self.player.music_level(), "45%")

    def test_other_intents_end_volume_followup(self):
        handle = self.speaker("model").harness.handle
        for other in ["停止音乐", "新对话", "太阳为什么会发光", "播放《再小一点》"]:
            with self.subTest(other=other):
                handle("音量调到百分之三十")
                handle(other)
                self.models.reply.reset_mock()
                handle("再小一点")
                self.models.reply.assert_called_once_with("再小一点")
                self.assertEqual(self.player.music_level(), "30%")
        self.music.search.assert_called_once_with("《再小一点》")
        self.models.reset.assert_called_once()
        self.agent.reply.assert_not_called()

    def test_report_volume_locally_then_accept_followup(self):
        speaker = self.speaker("off")
        with patch.object(self.player, "say") as say:
            speaker.execute("现在音量多少？")
            self.models.speak.assert_called_once_with("音乐音量是百分之35。")
            say.assert_called_once_with(self.models.speak.return_value)
        speaker.execute("再大点")
        for phrase in ["现在音量是多少", "音量是多少", "音乐音量多少"]:
            with self.subTest(phrase=phrase):
                self.assertEqual(speaker.harness.handle(phrase), "音乐音量是百分之45。")
        self.models.reply.assert_not_called()
        self.agent.reply.assert_not_called()

    def test_large_rise_reports_actual_level_without_using_an_agent(self):
        handle = self.speaker("openclaw").harness.handle
        self.assertIn("百分之55", handle("音量调到一百"))
        self.assertEqual(self.player.music_level(), "55%")
        self.assertIsNone(handle("再小一点"))
        self.assertEqual(self.player.music_level(), "45%")
        self.agent.reply.assert_not_called()

    def test_off_speaks_guidance_without_sending_the_question(self):
        speaker = self.speaker("off")
        phrases = ["天气怎么样", "问助手，天气怎么样", "再小一点", "怎么取消静音"]
        with patch.object(self.player, "say") as say:
            for phrase in phrases:
                speaker.execute(phrase)
            self.assertEqual(say.call_count, len(phrases))
        self.assertEqual(self.models.speak.call_count, len(phrases))
        for phrase, spoken in zip(phrases, self.models.speak.call_args_list):
            self.assertIn("帮助", spoken.args[0])
            self.assertNotIn(phrase, spoken.args[0])
        self.models.reply.assert_not_called()
        self.agent.reply.assert_not_called()
        self.music.search.assert_not_called()

    def test_agent_requires_explicit_prefix_and_nonempty_question(self):
        handle = self.speaker("openclaw").harness.handle
        for text in ["问助手", "问助手，", "问助手？", "问助手！", "问助手：", "问助手 : …",
                     "请问助手天气如何", "我想问助手"]:
            with self.subTest(text=text), self.assertRaises(ModelError):
                handle(text)
        handle("音乐小一点")
        handle("播放问助手")
        self.music.search.assert_called_once_with("问助手")
        self.assertEqual(self.player.music_level(), "25%")
        self.agent.reply.assert_not_called()
        self.models.reply.assert_not_called()

    def test_agent_failure_never_falls_back_to_model(self):
        speaker = self.speaker("openclaw")
        self.agent.reply.side_effect = ModelError("助手离线")
        with self.assertRaisesRegex(ModelError, "助手离线"):
            speaker.execute("问助手： 今天几号？")
        self.agent.reply.assert_called_once_with("今天几号？")
        self.models.reply.assert_not_called()
        self.models.speak.assert_not_called()

    def test_agent_answer_is_spoken_not_executed_and_reset_stays_local(self):
        speaker = self.speaker("openclaw")
        speaker.execute("播放测试歌曲")
        self.agent.reply.return_value = "停止音乐"
        with patch.object(self.player, "say") as say:
            speaker.execute("问助手，暂停音乐")
            self.agent.reply.assert_called_once_with("暂停音乐")
            self.models.speak.assert_called_once_with("停止音乐")
            say.assert_called_once_with(self.models.speak.return_value)
        self.assertIsNotNone(self.player.song)
        self.assertFalse(self.player.paused)
        speaker.execute("结束对话")
        self.models.reset.assert_called_once()
        self.agent.reset.assert_called_once()
        self.assertEqual(self.agent.reply.call_args_list, [call("暂停音乐")])
        self.models.reply.assert_not_called()
