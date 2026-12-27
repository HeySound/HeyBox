"""One-shot, in-session speaker timers. No OS jobs, files or arbitrary actions."""
from datetime import datetime, timedelta
from math import ceil
import re
from time import monotonic
from unicodedata import normalize

_DIGITS = "零一二三四五六七八九"
_NUMBER = r"[0-9一二三四五六七八九十两零〇]{1,3}"
_DURATION = rf"{_NUMBER}个?(?:秒钟?|分钟?|小时|钟头)|半个?小时|一刻钟"
_SLEEP = re.compile(rf"(?:再放|再播|定时)?({_DURATION})(?:以?后)?(?:自动)?"
                    r"(?:停止播放|停止音乐|停歌|关掉音乐|关闭音乐|关音乐|停止放歌|停止)")
_COUNTDOWN = re.compile(rf"(?:定|设|设置|开始)?(?:一个|个)?({_DURATION})(?:的)?(?:计时器|计时|倒计时|定时器|后提醒我)"
                        rf"|(?:倒计时|计时|定时)(?:器)?({_DURATION})")
_ALARM = re.compile(rf"(?:定|设|设置)?(?:一个|个)?(今天|明天)?(早上|上午|凌晨|晚上|下午|中午)?"
                    rf"({_NUMBER})(?:点|时|:)(?:({_NUMBER})分?|(半|整))?(?:的)?(?:闹钟|叫我起床|叫醒我|提醒我)")


def _number(token):
    token = token.replace("两", "二").replace("〇", "零")
    if token.isdecimal():
        return int(token)
    if len(token) == 1 and token in _DIGITS:
        return _DIGITS.index(token)
    if len(token) == 2 and token[0] == "零" and token[1] in _DIGITS:
        return _DIGITS.index(token[1])
    tens = re.fullmatch(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)", token)
    if tens:
        return 10 * _DIGITS.index(tens[1] or "一") + _DIGITS.index(tens[2] or "零")
    return -1


def _duration(text):
    if text in ("半小时", "半个小时"):
        return 1800
    if text == "一刻钟":
        return 900
    number, unit = re.fullmatch(rf"({_NUMBER})个?(.+)", text).groups()
    return _number(number) * {"秒": 1, "分": 60, "小": 3600, "钟": 3600}[unit[0]]


def _remaining(seconds):
    seconds = max(0, ceil(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return "".join(f"{n}{unit}" for n, unit in [(hours, "小时"), (minutes, "分钟"), (seconds, "秒")] if n) or "零秒"


def _when(moment):
    return f"{moment.month}月{moment.day}日{moment.hour}点" + (f"{moment.minute}分" if moment.minute else "整")


class Timers:
    def __init__(self):
        self.sleep = self.countdown = self.alarm = None

    def command(self, text, playing):
        text = re.sub(r"^(?:请)?(?:帮我|给我)?", "", normalize("NFKC", text))
        if text in ("取消定时停止", "取消定时关闭", "取消定时关音乐", "取消定时停歌", "取消睡眠定时"):
            self.sleep = None
            return "已取消定时停歌。"
        if text in ("取消闹钟", "删除闹钟", "关闭闹钟"):
            self.alarm = None
            return "已取消闹钟。"
        if text in ("取消倒计时", "取消计时", "停止计时", "停止倒计时", "取消计时器"):
            self.countdown = None
            return "已取消倒计时。"
        if text in ("闹钟几点", "闹钟是几点", "查看闹钟"):
            return "闹钟是" + _when(self.alarm) + "。" if self.alarm else "还没有设置闹钟。"
        if text in ("倒计时还有多久", "还剩多少时间", "计时器还剩多久", "还有多久停歌"):
            stop = text == "还有多久停歌"
            end = self.sleep if stop else self.countdown
            if end is None:
                return "没有定时停歌。" if stop else "没有倒计时。"
            return "还有" + _remaining(end - monotonic()) + ("停歌。" if stop else "。")
        sleep = _SLEEP.fullmatch(text)
        countdown = _COUNTDOWN.fullmatch(text)
        if sleep or countdown:
            seconds = _duration(sleep[1] if sleep else countdown[1] or countdown[2])
            if not 1 <= seconds <= 86400:
                return "请设置一秒到二十四小时之间的时间。"
            if sleep:
                if not playing:
                    return "请先播放音乐，再定时停歌。"
                self.sleep = monotonic() + seconds
                return _remaining(seconds) + "后停止播放。"
            self.countdown = monotonic() + seconds
            return "已开始" + _remaining(seconds) + "倒计时。"
        alarm = _ALARM.fullmatch(text)
        if not alarm:
            return
        day, period, hour, minute, fraction = alarm.groups()
        hour = _number(hour)
        minute = _number(minute) if minute else 30 if fraction == "半" else 0
        if not (0 <= hour < 24 and 0 <= minute < 60) or (period and hour > 12):
            return "闹钟时间无效，请再说一遍。"
        if period in ("下午", "晚上", "中午") and hour < 12:
            hour += 12
        elif period in ("凌晨", "上午", "早上") and hour == 12:
            hour = 0
        now = datetime.now()
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if day == "今天" and at <= now:
            return "今天的这个时间已经过了。"
        if day == "明天" or at <= now:
            at += timedelta(days=1)
        self.alarm = at
        return "已设置" + _when(at) + "的闹钟。"

    def due(self):
        if self.countdown is not None and monotonic() >= self.countdown:
            self.countdown = None
            return "倒计时结束了。"
        if self.alarm is not None and datetime.now() >= self.alarm:
            self.alarm = None
            return "闹钟时间到了。"
