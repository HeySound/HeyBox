"""Local voice routing with a silent, in-memory music player and controlled time."""
from concurrent.futures import Future
from datetime import datetime
import unittest
from unittest.mock import Mock, patch

from heybox import audio, harness, settings, timers
from heybox.music import MusicError, Track


class LocalSpeakerTest(unittest.TestCase):
    def setUp(self):
        self.config = dict(settings.DEFAULTS, music_username="stub")
        self.models, self.executor = Mock(), Mock()
        self.music = self.enterContext(patch.object(settings, "music")).return_value
        self.player = audio.Player(35)
        self.output = self.player.playback()
        next(self.output)
        self.addCleanup(self.output.close)
        self.speaker = self.new_speaker()
        self.say = self.speaker.handle
        self.tracks = [Track(str(i), f"样本{i}", "测试") for i in range(2)]
        for method in (self.music.favorites, self.music.playlist, self.music.search, self.music.random_songs):
            method.return_value = self.tracks
        self.data = self.music.download.return_value = audio.wav(bytes(3200))

    def new_speaker(self):
        return harness.SpeakerHarness(self.config, self.models, self.player, Mock())

    def tearDown(self):
        self.models.reply.assert_not_called()

    def finish(self):
        for _ in range(20):
            self.output.send(480)
        self.assertTrue(self.player.finished.is_set())
        self.assertIsNone(self.player.song)

    def pending(self, index):
        self.finish()
        f = self.executor.submit.return_value = Future()
        f.set_running_or_notify_cancel()
        self.speaker.advance(self.executor)
        self.executor.submit.assert_called_with(self.music.download, self.tracks[index],
                                                cancel=self.speaker.pending.token)
        return f

    def test_complete_commands_only(self):
        for phrase in ("音乐", "别调大音乐", "如果我说停止播放", "不要停止播放", "音乐是什么", "天气预报的原理"):
            self.assertEqual(self.say(phrase), harness.skills.GUIDANCE)
        self.music.download.assert_not_called()
        self.say("播放停止")
        self.music.search.assert_called_once_with("停止")
        self.say("播放歌单 通勤")
        self.music.playlist.assert_called_once_with("通勤")
        self.say("播放我的收藏")
        self.music.favorites.assert_called_once()
        self.say("随便放点音乐")
        self.music.random_songs.assert_called_once()
        self.assertEqual(self.player.music_level(), "35%")

    def test_volume_changes_music_only(self):
        for phrase, level in [("音乐声音大一点", "45%"), ("把音乐调到百分之三十", "30%"),
                              ("调小音乐", "20%"), ("调大音乐", "30%"), ("音乐太响了", "20%"),
                              ("把音乐静音", "已静音"), ("恢复音乐声音", "20%"),
                              ("音乐音量调到零", "已静音"), ("取消静音", "20%")]:
            self.say(phrase)
            self.assertEqual(self.player.music_level(), level, phrase)
            self.assertEqual(self.player.gain, .35)
        self.assertIn("百分之20", self.say("现在音乐声音多大"))

    def test_stop_in_flight_does_not_start_next(self):
        for command in ("把音乐关了", "终止播放", "停止", "停歌", "关闭音乐", "终止音乐", "音乐停掉"):
            self.say("播放我的收藏")
            self.say("半小时后停歌")
            f = self.pending(1)
            token = self.speaker.pending.token
            self.say(command)
            with self.assertRaisesRegex(MusicError, "取消"):
                token.check()
            f.set_result(self.data)
            self.speaker.advance(self.executor)
            self.assertIsNone(self.player.song, command)
            self.assertIsNone(self.speaker.pending)
            self.assertIsNone(self.speaker.timers.sleep)
            self.assertFalse(self.speaker.tracks)
            with self.assertRaises(MusicError):
                self.say("继续播放")

    def test_single_track_and_artist_album(self):
        self.say("播放样本")
        self.finish()
        self.speaker.advance(self.executor)
        self.executor.submit.assert_not_called()
        self.say("放几首测试的歌")
        self.pending(1).set_result(self.data)
        self.speaker.advance(self.executor)
        self.assertEqual(self.speaker.index, 1)
        self.finish()
        self.speaker.advance(self.executor)
        self.assertIsNone(self.speaker.pending)

    def test_pause_during_fetch_then_loop_and_repeat(self):
        self.say("播放我的收藏")
        f = self.pending(1)
        self.assertEqual(self.say("当前播放状态"), "正在读取歌曲。")
        self.say("暂停音乐")
        self.assertEqual(self.say("音乐暂停了吗"), "音乐已暂停。")
        self.speaker.pending.token.check()
        f.set_result(self.data)
        self.speaker.advance(self.executor)
        self.assertIsNone(self.player.song)
        self.assertEqual(self.say("播放状态"), "音乐已暂停。")
        self.say("继续播放")
        self.speaker.advance(self.executor)
        self.assertEqual(self.speaker.index, 1)
        self.say("单曲循环")
        self.pending(1).set_result(self.data)
        self.speaker.advance(self.executor)
        self.say("列表循环")
        self.pending(0).set_result(self.data)
        self.speaker.advance(self.executor)
        self.assertEqual(self.speaker.index, 0)
        self.say("取消循环")
        self.assertEqual(self.speaker.order, "normal")

    def test_failed_fetch_is_reported_once(self):
        self.say("随机播放")
        self.pending(1).set_exception(MusicError("连接失败"))
        with self.assertRaisesRegex(MusicError, "连接失败"):
            self.speaker.advance(self.executor)
        self.speaker.advance(self.executor)
        self.executor.submit.assert_called_once()
        self.assertIsNone(self.player.song)

    def test_reload_uses_new_network_and_separates_libraries(self):
        self.say("播放我的收藏")
        f = self.pending(1)
        old_token = self.speaker.pending.token
        self.say("暂停音乐")
        new = self.new_speaker()
        new.inherit(self.speaker, same_library=True, same_network=False)
        with self.assertRaisesRegex(MusicError, "取消"):
            old_token.check()
        self.assertEqual(new.handle("播放状态"), "音乐已暂停。")
        f.set_result(self.data)
        new.handle("继续播放")
        self.executor.submit.return_value = Future()
        new.advance(self.executor)
        self.assertEqual(self.executor.submit.call_count, 2)
        self.assertIsNone(self.player.song)
        newer = self.new_speaker()
        token = new.pending.token
        newer.inherit(new, same_library=False, same_network=True)
        with self.assertRaisesRegex(MusicError, "取消"):
            token.check()
        self.assertFalse(newer.tracks)
        self.assertTrue(self.executor.submit.return_value.cancelled())

    def test_turn_or_playlist_change_retires_previous_download_first(self):
        self.say("播放我的收藏")
        self.pending(1)
        token = self.speaker.pending.token

        def search(_):
            with self.assertRaisesRegex(MusicError, "取消"):
                token.check()
            return []

        self.music.search.side_effect = search
        with self.assertRaisesRegex(MusicError, "没有找到"):
            self.say("播放不存在的歌")
        self.assertTrue(self.player.finished.is_set())
        self.executor.submit.return_value = Future()
        self.speaker.advance(self.executor)
        token = self.speaker.pending.token
        self.say("单曲循环")
        with self.assertRaisesRegex(MusicError, "取消"):
            token.check()
        self.assertTrue(self.player.finished.is_set())

    def test_stop_timer_works_while_paused_after_reload(self):
        self.say("播放我的收藏")
        self.say("暂停音乐")
        with patch.object(timers, "monotonic", return_value=12):
            self.say("半小时后停歌")
        new = self.new_speaker()
        new.inherit(self.speaker, same_library=False, same_network=True)
        with patch.object(harness, "monotonic", return_value=1812):
            new.advance(self.executor)
        self.assertFalse(self.player.paused)
        self.assertIsNone(self.player.song)


class TimerTest(unittest.TestCase):
    def setUp(self):
        self.timers = timers.Timers()
        self.clock = self.enterContext(patch.object(timers, "monotonic", return_value=0))
        self.date = self.enterContext(patch.object(timers, "datetime"))
        self.date.now.return_value = datetime(2026, 12, 31, 20, 40)

    def test_countdown_and_sleep_are_independent(self):
        command = self.timers.command
        self.assertIn("先播放", command("半小时后停歌", False))
        self.assertIn("30分钟", command("再放半个小时停止播放", True))
        self.assertIn("15分钟", command("倒计时一刻钟", True))
        self.assertIn("5分钟", command("设置五分钟倒计时", True))
        self.clock.return_value = 241
        self.assertIn("59秒", command("倒计时还有多久", True))
        self.assertIsNone(self.timers.due())
        self.clock.return_value = 300
        self.assertIn("倒计时", self.timers.due())
        self.assertIsNone(self.timers.due())
        self.assertIn("25分钟", command("还有多久停歌", True))
        command("取消定时停歌", True)
        self.assertIsNone(self.timers.sleep)
        for invalid in ("零秒倒计时", "25小时倒计时"):
            self.assertIn("之间", command(invalid, False))
        self.assertIsNone(self.timers.countdown)

    def test_alarm_is_local_and_one_shot(self):
        def say(text):
            return self.timers.command(text, False)
        self.assertIn("过了", say("今天八点闹钟"))
        self.assertIn("无效", say("25点闹钟"))
        self.assertIn("无效", say("12:60闹钟"))
        self.assertIn("21点30分", say("设置晚上九点半的闹钟"))
        say("取消闹钟")
        self.assertIsNone(self.timers.alarm)
        say("明天早上八点叫我起床")
        self.assertIn("1月1日8点整", say("闹钟几点"))
        self.assertIsNone(self.timers.due())
        self.date.now.return_value = datetime(2027, 1, 1, 8)
        self.assertIn("闹钟", self.timers.due())
        self.assertIsNone(self.timers.due())
