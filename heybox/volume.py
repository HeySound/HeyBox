"""Whole-utterance volume commands for HeyBox's in-memory software mixer."""
from dataclasses import dataclass
import re
from typing import Literal
import unicodedata


@dataclass(frozen=True)
class VolumeCommand:
    action: Literal["change", "set", "mute", "unmute"]
    amount: int = 0


_TARGET = r"(?:(?:音乐|音箱|扬声器|喇叭)的?)?(?:音量|声音)"
_UP = ("调大", "调高", "提高", "增大", "加大", "增加", "开大", "放大", "升高", "加", "增")
_DOWN = ("调小", "调低", "降低", "减小", "减少", "关小", "放小", "减")
_VERB = "|".join(_UP + _DOWN)
_LITTLE = r"(?:一?点儿?|一?些)"
_DIGITS = "零一二三四五六七八九"
_STEP = 10
_MAX_RISE = 20


def _points(text):
    """Recognize a whole percentage or a count of percentage points, 0 through 100."""
    match = re.fullmatch(r"(百分之)?([0-9]{1,3}|[零〇一二两三四五六七八九十百]{1,3})(%|个百分点|个点|格)?", text)
    if not match or (match[1] and match[3]):
        return None
    value = match[2].replace("两", "二").replace("〇", "零")
    if value.isdecimal():
        number = int(value)
        return number if number <= 100 else None
    if value == "一百":
        return 100
    if len(value) == 1 and value in _DIGITS:
        return _DIGITS.index(value)
    tens = re.fullmatch(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)", value)
    if tens:
        return 10 * _DIGITS.index(tens[1] or "一") + _DIGITS.index(tens[2] or "零")
    return None


def parse_volume(text: str, *, followup: bool = False) -> VolumeCommand | None:
    """Accept bare size adjustments only when the caller has volume context."""
    phrase = "".join(unicodedata.normalize("NFKC", text).split()).strip(",。.!！")
    phrase = re.sub(r"^(?:请|麻烦)?(?:帮我|给我)?(?:把|将)?", "", phrase).removesuffix("吧")
    phrase = re.sub(r"^(?:这首歌|歌曲|歌声|播放的音乐|歌)(?:的)?(?=音量|声音|再?[大小]|调)", "音乐", phrase)
    phrase = re.sub(r"^音乐的?(?=(?:再)?调(?:到|至|成|为|大|小|低|高)|设为|开到)", "音乐音量", phrase)
    phrase = re.sub(rf"^({_VERB})音乐$", r"音乐音量\1", phrase)
    sound = re.sub(r"^音乐的?", "", phrase)
    if phrase in ("关闭音乐声音", "关掉音乐声音", "关闭音乐的声音", "关掉音乐的声音", "音乐声音关掉"):
        return VolumeCommand("mute")
    if phrase in ("恢复音乐声音", "恢复音乐的声音", "取消音乐静音", "解除音乐静音", "打开音乐声音"):
        return VolumeCommand("unmute")
    if phrase in ("音乐太大声了", "音乐太响了", "音乐声音太大了", "音乐声音小点儿"):
        return VolumeCommand("change", -_STEP)
    if phrase in ("音乐声音太小了", "音乐太小声了", "音乐听不清"):
        return VolumeCommand("change", _STEP)
    if re.fullmatch(r"(?:打开|开启)?静音(?:模式|一下)?|(?:关掉|关闭)声音|声音关掉", sound):
        return VolumeCommand("mute")
    if re.fullmatch(r"(?:取消|解除|关闭|关掉)静音(?:模式)?|恢复(?:音量|声音)|打开声音", sound):
        return VolumeCommand("unmute")

    short = re.fullmatch(rf"再?(大声|小声|调大|调小|大|小){_LITTLE}", sound)
    if short and (followup or phrase.startswith("音乐") or short[1] not in ("大", "小")):
        return VolumeCommand("change", _STEP if "大" in short[1] else -_STEP)
    phrase = re.sub(rf"^({_VERB})({_TARGET})", r"\2\1", phrase)
    target = re.fullmatch(rf"{_TARGET}再?(.+)", phrase)
    if not target:
        return None
    command = target[1]
    absolute = re.sub(rf"^(?:{_VERB}|调节|调整|调|设|设置|开|改)?(?:到|至|成|为)", "", command)
    level = _points(absolute)
    if level is not None:
        return VolumeCommand("set", level) if level else VolumeCommand("mute")

    relative = re.fullmatch(rf"({_VERB}|大|小)(.*)", command)
    if not relative:
        return None
    verb, amount = relative.groups()
    if re.fullmatch(_LITTLE, amount):
        delta = _STEP
    elif verb in ("大", "小"):  # “声音大” might be a description.
        return None
    else:
        delta = _points(amount) if amount else _STEP
    if not delta:
        return None
    return VolumeCommand("change", delta if verb in _UP or verb == "大" else -delta)


class Volume:
    """Only affects samples rendered by this instance. Muting preserves the last level."""
    def __init__(self, level: int):
        if type(level) is not int:
            raise ValueError("音量必须是整数")
        self._level = max(1, min(100, level))
        self._muted = False
        self.limited = False

    @property
    def level(self) -> int:
        return self._level

    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def gain(self) -> float:
        return 0.0 if self._muted else self._level / 100

    def apply(self, command: VolumeCommand) -> str:
        self.limited = False
        if command.action == "mute":
            self._muted = True
            return "已静音"
        if command.action == "unmute":
            self._muted = False
            return f"音量 {self._level}%"
        if command.action not in ("change", "set") or type(command.amount) is not int:
            raise ValueError("音量指令无效")

        # An explicit unmute restores the saved level. Other increases start from audible gain.
        current = 0 if self._muted else self._level
        requested = current + command.amount if command.action == "change" else command.amount
        if self._muted and requested <= 0:
            return "已静音"
        self._level = max(1, min(100, requested, current + _MAX_RISE))
        self._muted = False
        self.limited = min(requested, 100) > current + _MAX_RISE
        prefix = "已限制单次增幅，" if self.limited else ""
        return f"{prefix}音量 {self._level}%"
