"""Verify keyword compilation offline with a tiny vocabulary and no model files."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from heybox import audio, settings, wakewords


class WakeWordsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for model in ("encoder", "decoder", "joiner"):
            (self.root / f"{model}.onnx").touch()
        self.tokens = self.root / "tokens.txt"
        units = "n ǐ h ǎo x iǎo f ēi īng ài ch óng q ìng".split()
        self.tokens.write_text("".join(f"{token} {i}\n" for i, token in enumerate(units)))
        self.enterContext(patch.dict(os.environ, TRIM_PKGTMP=str(self.root)))

    def test_pronunciation_and_homophones(self):
        self.assertEqual(wakewords.compile_words(settings.WORDS, self.tokens),
                         "n ǐ h ǎo x iǎo f ēi @你好小飞\nx iǎo f ēi x iǎo f ēi @小飞小飞\n")
        self.assertEqual(wakewords.compile_words(["重庆你好"], self.tokens),
                         "ch óng q ìng n ǐ h ǎo @重庆你好\n")
        self.assertEqual(wakewords.compile_words(["你好小爱"], self.tokens),
                         "n ǐ h ǎo x iǎo ài @你好小爱\n")
        with self.assertRaisesRegex(wakewords.WakeWordError, "读音相同"):
            wakewords.compile_words(["你好小飞", "你好小菲"], self.tokens)

    def test_private_file_contains_only_selected_phrases_then_disappears(self):
        paths = []

        def inspect(**kwargs):
            path = Path(kwargs["keywords_file"])
            self.assertEqual(path.parent.resolve(), self.root.resolve())
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            self.assertEqual(path.read_text(), "n ǐ h ǎo x iǎo x īng @你好小星\n")
            paths.append(path)
            raise RuntimeError("simulated decoder failure")

        with patch.object(audio.sherpa_onnx, "KeywordSpotter", side_effect=inspect):
            with self.assertRaisesRegex(RuntimeError, "decoder failure"):
                audio.Wake(["你好小星"], self.root)
        self.assertFalse(paths[0].exists())

    def test_unsupported_pronunciation_does_not_reach_native_decoder(self):
        with patch.object(audio.sherpa_onnx, "KeywordSpotter") as decoder:
            with self.assertRaisesRegex(audio.AudioError, "不支持该读音"):
                audio.Wake(["喇叭你好"], self.root)
            decoder.assert_not_called()
