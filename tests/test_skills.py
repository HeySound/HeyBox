"""Local command routing with a fixed NAS clock and no device or network access."""
from datetime import datetime
import unittest
from unittest.mock import Mock, patch

from heybox import settings, skills
from heybox.assistant import Assistant
from heybox.models import ModelError
from heybox.music import MusicError, Track


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(skills, "datetime")).now
        self.clock.return_value = datetime(2024, 2, 29, 14, 5)
        self.models = self.enterContext(patch.object(settings, "models")).return_value
        self.music = self.enterContext(patch.object(settings, "music")).return_value
        self.agent = self.enterContext(patch.object(settings, "OpenClaw")).return_value
        self.player = Mock(song=None, paused=False, duck=True)
        self.player.music_level.return_value = "35%"
        self.player.adjust_music.return_value = None

    def speaker(self, mode="off", *, music=False):
        cfg = dict(settings.DEFAULTS, dialog=mode, music_mode="external", music_username="stub" if music else "")
        return Assistant(cfg, self.player, Mock())

    def test_calendar_and_greetings_route_locally_in_all_modes(self):
        for mode in ("off", "model", "openclaw"):
            handle = self.speaker(mode).harness.handle
            for text, expected in [
                ("请问，现在 几点钟了？", "现在是十四点零五分。"),
                ("报一下时间。", "现在是十四点零五分。"),
                ("宝一下现在的时间", "现在是十四点零五分。"),
                ("能告诉我现在几点了吗", "现在是十四点零五分。"),
                ("播报一下现在的时间", "现在是十四点零五分。"),
                ("现在时间是几点钟了", "现在是十四点零五分。"),
                ("今天是几月几号，星期几？", "今天是二零二四年二月二十九日，星期四。"),
                ("请告诉我今天几号", "今天是二零二四年二月二十九日，星期四。"),
                ("今天的日期是什么？", "今天是二零二四年二月二十九日，星期四。"),
                ("今天是星期几", "今天是星期四。"),
                ("今天礼拜几呀", "今天是星期四。"),
                ("周几", "今天是星期四。"),
                ("你好啊！", "你好，我在。"),
                ("你在吗", "你好，我在。"),
                ("早上好", "早上好。"),
            ]:
                with self.subTest(text=text, mode=mode):
                    self.assertEqual(handle(text), expected)
        self.models.reply.assert_not_called()
        self.agent.reply.assert_not_called()
        self.music.search.assert_not_called()

    def test_short_recognizer_outputs_remain_local(self):
        handle = self.speaker("model").harness.handle
        for phrase in ("今天星期", "今天是星期", "今天周"):
            self.assertEqual(handle(phrase), "今天是星期四。")
        for phrase in ("当前播放状状态", "音乐停了吗"):
            self.assertEqual(handle(phrase), "当前没有播放音乐。")
        self.models.reply.assert_not_called()

    def test_fresh_clock_per_request_and_year_boundary(self):
        handle = self.speaker().harness.handle
        self.clock.side_effect = [datetime(2023, 12, 31, 23, 59), datetime(2023, 12, 31, 23, 59),
                                  datetime(2024, 1, 1), datetime(2024, 1, 1), datetime(2024, 1, 1, 2, 10)]
        self.assertEqual(handle("现在几点"), "现在是二十三点五十九分。")
        self.assertEqual(handle("日期"), "今天是二零二三年十二月三十一日，星期日。")
        self.assertEqual(handle("报时"), "现在是零点整。")
        self.assertEqual(handle("今天几月几日"), "今天是二零二四年一月一日，星期一。")
        self.assertEqual(handle("几点几分"), "现在是两点十分。")

    def test_help_depends_on_selected_features(self):
        basic = self.speaker().harness.handle("你能做什么？")
        self.assertIn("报时", basic)
        self.assertIn("接入飞牛音乐后", basic)
        self.assertNotIn("提问", basic)
        self.assertIn("直接向我提问", self.speaker("model").harness.handle("帮助"))
        agent = self.speaker("openclaw", music=True).harness.handle("你有什么功能")
        self.assertIn("问助手", agent)
        self.assertIn("下一首", agent)
        self.models.reply.assert_not_called()
        self.agent.reply.assert_not_called()

    def test_status_uses_live_player_even_when_ducked(self):
        box = self.speaker("model", music=True)
        box.harness.tracks = [Track("stale", "private-title", "private-artist")]
        box.execute("播放状态")
        self.models.speak.assert_called_once_with("当前没有播放音乐。")
        self.player.song = object()
        box.execute("现在在放歌吗？")
        self.models.speak.assert_called_with("正在播放音乐。")
        self.player.music_level.return_value = "已静音"
        box.execute("当前播放状态")
        self.models.speak.assert_called_with("正在播放音乐，已静音。")
        self.player.paused = True
        box.execute("音乐暂停了吗")
        self.models.speak.assert_called_with("音乐已暂停，已静音。")
        self.assertTrue(self.player.paused)
        self.assertTrue(self.player.duck)
        self.music.search.assert_not_called()
        self.models.reply.assert_not_called()

    def test_song_titles_and_volume_keep_their_meaning(self):
        handle = self.speaker("model", music=True).harness.handle
        self.music.search.return_value = [Track("id", "测试", "测试")]
        for title in ("现在几点", "帮助", "你好", "今天星期几", "《播放状态》", "问助手"):
            self.assertIsNone(handle("请帮我播放" + title))
            self.music.search.assert_called_with(title)
        handle("音量调大")
        handle("现在几点")
        handle("再小一点")
        self.player.adjust_music.assert_called_once()
        self.models.reply.assert_called_once_with("再小一点")

    def test_do_not_steal_open_questions_or_explicit_agent_requests(self):
        handle = self.speaker("model").harness.handle
        for question in ("你好，为什么天是蓝色的？", "现在几点去车站合适", "美国现在几点",
                         "今天是什么节日", "明天星期几", "你能帮我做什么菜", "帮助我理解潮汐"):
            handle(question)
            self.models.reply.assert_called_with(question)
        handle = self.speaker("openclaw").harness.handle
        handle("问助手，今天几号？")
        self.agent.reply.assert_called_once_with("今天几号？")
        with self.assertRaises(ModelError):
            handle("明天星期几")

    def test_unknown_and_failed_requests_do_not_read_back_private_data(self):
        box = self.speaker(music=True)
        box.execute("问助手，private-input")
        self.models.speak.assert_called_once_with(skills.GUIDANCE)
        self.assertNotIn("private-input", skills.GUIDANCE)
        self.music.search.side_effect = MusicError("private-upstream")
        with self.assertRaises(MusicError):
            box.execute("播放测试歌曲")
        self.models.speak.assert_called_once_with(skills.GUIDANCE)
        self.models.reply.assert_not_called()
        self.agent.reply.assert_not_called()
