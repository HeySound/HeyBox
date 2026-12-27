import unittest

from heybox.volume import Volume, VolumeCommand, parse_volume


class ParseVolumeTest(unittest.TestCase):
    def test_steps(self):
        for delta, phrases in [
            (10, ["音量调大", "调高音量", "大声点", "请帮我把音量再调大一点儿！", "声音大点", "再大声一些"]),
            (-10, ["音量调小", "小声点", "再调小一点", "把声音调低点吧", "降低音量", "音乐的音量小一点"]),
            (5, ["音量增加五个百分点", "音量增五", "音量加5%", "提高音量百分之五", "把声音调大五个点"]),
            (-12, ["音量降低百分之十二", "声音减12", "音量减少１２％", "调小音量十二格"]),
        ]:
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    self.assertEqual(parse_volume(phrase), VolumeCommand("change", delta))

    def test_music_target_and_short_followups(self):
        for phrase in ["把音乐调小一点", "声音小一点", "音乐再小点"]:
            self.assertEqual(parse_volume(phrase), VolumeCommand("change", -10))
        for phrase in ["音乐声音再大一点", "音乐大一点", "请把音乐调大点"]:
            self.assertEqual(parse_volume(phrase), VolumeCommand("change", 10))
        self.assertEqual(parse_volume("音乐静音"), VolumeCommand("mute"))
        self.assertEqual(parse_volume("音乐取消静音"), VolumeCommand("unmute"))
        for text, delta in [("再小一点", -10), ("再大点", 10), ("小点儿", -10), ("大一些吧", 10)]:
            self.assertIsNone(parse_volume(text))
            self.assertEqual(parse_volume(text, followup=True), VolumeCommand("change", delta))
        for text in ["播放音乐静音", "来一首《再大点》", "我想听音乐大一点", "音乐大一点好吗",
                     "再大点是什么意思", "声音小一点？", "音乐关掉", "音乐大", "再小"]:
            self.assertIsNone(parse_volume(text, followup=True))

    def test_levels(self):
        for level, phrase in [(30, "音量调到百分之三十"), (30, "音量调到 ３０％。"), (2, "声音设为百分之二"),
                              (11, "把音箱音量设置成十一"), (39, "音量三十九"), (87, "声音调至87"),
                              (100, "音量开到一百"), (20, "请把音量调整为百分之二十")]:
            with self.subTest(phrase=phrase):
                self.assertEqual(parse_volume(phrase), VolumeCommand("set", level))

    def test_mute_and_unmute(self):
        for phrase in ["静音", "开启静音模式", "音量调到零", "音量调到0%", "关掉声音", "声音关掉"]:
            self.assertEqual(parse_volume(phrase), VolumeCommand("mute"))
        for phrase in ["恢复音量", "恢复声音", "解除静音", "取消静音", "关闭静音模式"]:
            self.assertEqual(parse_volume(phrase), VolumeCommand("unmute"))

    def test_unrelated_and_ambiguous_speech(self):
        for phrase in ["", "音量", "声音大", "小声", "调大", "增加十个百分点", "小声点是什么意思",
                       "怎么取消静音", "静音是什么", "音量调大有什么影响", "音量调到百分之三十好吗",
                       "不要静音", "别调大音量", "告诉我音量", "请播放《静音》", "播放大声点", "我想听恢复音量",
                       "播放音量调大", "音量调大再播放歌曲", "音量调到负十", "音量调到101", "音量调到三十十",
                       "音量加0%", "音量加十分钟", "音量调到0.5", "音量调到百分之十%", "音量加一百零一"]:
            with self.subTest(phrase=phrase):
                self.assertIsNone(parse_volume(phrase))


class VolumeTest(unittest.TestCase):
    def test_changes_are_relative_and_limited(self):
        volume = Volume(35)
        self.assertEqual(volume.gain, .35)
        for phrase, level in [("大声点", 45), ("音量减五", 40), ("音量调到百分之三十", 30),
                              ("音量加百分之五十", 50), ("音量调到100", 70), ("音量调到90", 90),
                              ("音量调大", 100), ("音量调大", 100), ("音量减少一百", 1), ("小声点", 1)]:
            with self.subTest(phrase=phrase):
                self.assertIn(f"{level}%", volume.apply(parse_volume(phrase)))
                self.assertEqual(volume.level, level)
                self.assertFalse(volume.muted)
                self.assertEqual(volume.gain, level / 100)

    def test_mute_preserves_level_and_never_leaks_across_sessions(self):
        volume = Volume(77)
        for phrase in ["静音", "静音", "音量调到零", "小声点"]:
            self.assertEqual(volume.apply(parse_volume(phrase)), "已静音")
            self.assertEqual(volume.level, 77)
            self.assertTrue(volume.muted)
            self.assertEqual(volume.gain, 0.0)
        self.assertEqual(Volume(77).gain, .77)
        for phrase in ["恢复音量", "取消静音"]:
            self.assertIn("77%", volume.apply(parse_volume(phrase)))
            self.assertFalse(volume.muted)
            self.assertEqual(volume.gain, .77)
        volume.apply(parse_volume("静音"))
        volume.apply(parse_volume("音量调到百分之一百"))
        self.assertEqual(volume.gain, .20)

    def test_initial_level(self):
        self.assertEqual(Volume(-10).level, 1)
        self.assertEqual(Volume(190).level, 100)
        for value in (True, 0.5, "35"):
            with self.assertRaises(ValueError):
                Volume(value)
