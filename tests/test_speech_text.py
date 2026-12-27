import unittest

from heybox.speech_text import make_speakable


class SpeechTextTests(unittest.TestCase):
    def test_plain_chinese_and_decimals(self):
        for text in ("声波是机械波。", "3.14 是圆周率的近似值。", "还有 42% 的电量。"):
            self.assertEqual(make_speakable(text), text)

    def test_titles_and_lists(self):
        reply = "## **准备工作**\n1. 打开电源\n二、检查麦克风！\n（3）试听\n- 现在能听到了吗？"
        self.assertEqual(make_speakable(reply), "准备工作。打开电源。检查麦克风！试听。现在能听到了吗？")
        self.assertEqual(make_speakable("* First\n+ Second!"), "First. Second!")

    def test_link_text_images_and_bare_urls(self):
        reply = "> 参考[手册](https://example.org/a_(b))和![示意图](pic.png)。 🔉\nhttps://example.org/"
        self.assertEqual(make_speakable(reply), "参考手册和示意图。")
        self.assertEqual(make_speakable("见链接 https://example.org，稍后再试。"), "见链接，稍后再试。")

    def test_code_fences_and_inline_code(self):
        reply = "选择 `USB`。\n```python\nprint('ignored')\n```\n保存。\n~~~\n不读未闭合片段"
        self.assertEqual(make_speakable(reply), "选择 USB。保存。")

    def test_reasoning_never_spoken(self):
        reply = '<THINK data-id="test">前文\n<analysis>草稿</analysis>后文</THINK>答案。'
        self.assertEqual(make_speakable(reply), "答案。")
        self.assertEqual(make_speakable("答案。<reasoning>未结束"), "答案。")
        self.assertEqual(make_speakable("残留思考</think>答案。"), "答案。")
        self.assertEqual(make_speakable("答<think>隐藏</think>案。"), "答案。")

    def test_nothing_to_say(self):
        for text in ("", " # | **🚀 ", "<think>未结束", "```\n代码\n```", "https://example.org/"):
            self.assertEqual(make_speakable(text), "")

    def test_truncate_after_cleanup_prefer_complete_sentence(self):
        self.assertEqual(make_speakable("<think>" + "草" * 400 + "</think>答案。"), "答案。")
        self.assertEqual(make_speakable("先回答。" + "长" * 200), "先回答。")
        self.assertEqual(make_speakable("长" * 160), "长" * 160)
        self.assertEqual(make_speakable("长" * 161), "长" * 159 + "…")

    def test_malformed_delimiters(self):
        self.assertEqual(make_speakable("[" * 100_000), "")
        self.assertEqual(make_speakable("<" + " " * 100_000), "")
        self.assertLessEqual(len(make_speakable("[a](" + "(b)" * 20_000)), 160)
