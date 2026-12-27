"""Translate selected Mandarin phrases into this Zipformer's initial/final tokens."""
from functools import lru_cache
from pathlib import Path
import re

KEYWORDS = Path(__file__).with_name("keywords.txt")
PRESETS = {}
for line in KEYWORDS.read_text(encoding="utf-8").splitlines():
    phones, word = line.split(" @")
    PRESETS[word] = phones
TOKENS = Path(__file__).resolve().parents[1] / "models/kws/tokens.txt"
LEGACY = ("你好小盒", "小盒小盒", "你好小音")


class WakeWordError(ValueError):
    """Validation messages suitable for display. Never echo submitted text."""


@lru_cache(maxsize=32)
def _phones(word):
    # Import only for custom words. The dashboard never loads the audio runtime.
    from pypinyin import pinyin
    from pypinyin.contrib.tone_convert import to_finals_tone, to_initials

    result = []
    syllables = pinyin(word, errors="ignore")
    if len(syllables) != len(word):
        raise WakeWordError("无法确定部分汉字的读音，请换用常用汉字")
    for readings in syllables:
        initial = to_initials(readings[0], strict=False)
        final = to_finals_tone(readings[0], strict=False)
        if not final:
            raise WakeWordError("唤醒模型不支持该读音，请换用常用汉字")
        if initial:
            result.append(initial)
        result.append(final)
    return " ".join(result)


def compile_words(words, tokens_file=None):
    """Return only enabled keywords. Reject invalid tokens before calling native code."""
    if not isinstance(words, list) or not 1 <= len(words) <= len(PRESETS) + 1:
        raise WakeWordError("至少选择或填写一个唤醒词，可加入一个自定义词")
    if any(not isinstance(word, str) or not re.fullmatch(r"[一-鿿]{2,8}", word) for word in words):
        raise WakeWordError("自定义唤醒词请填写 2 至 8 个汉字，不含空格和标点")
    if sum(word not in PRESETS for word in words) > 1:
        raise WakeWordError("最多添加一个自定义唤醒词")
    phones = [PRESETS[word] if word in PRESETS else _phones(word) for word in words]
    if len(set(phones)) != len(words):
        raise WakeWordError("唤醒词重复或读音相同，请换一个词")
    if tokens_file is not None or any(word not in PRESETS for word in words):
        try:
            lines = (tokens_file or TOKENS).read_text(encoding="utf-8").splitlines()
        except OSError:
            raise WakeWordError("缺少唤醒模型词表，请检查应用包") from None
        known = {line.split()[0] for line in lines if line.strip()}
        if not all(unit in known for phrase in phones for unit in phrase.split()):
            raise WakeWordError("唤醒模型不支持该读音，请换用常用汉字")
    return "".join(f"{sound} @{word}\n" for sound, word in zip(phones, words))
