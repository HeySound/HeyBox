"""Short Chinese replies computed on the speaker. Match complete requests only."""
from datetime import datetime
import re


GUIDANCE = "我还没听懂。可以试试说“现在几点”或“今天星期几”，也可以说“帮助”。"

_DIGITS = "零一二三四五六七八九"
_TIME = re.compile(
    r"(?:帮我|给我)?(?:查询|查一?下|查查|查|报一?下|宝一下|播报(?:一下)?|说一下)(?:现在|当前)?的?时间"
    r"|(?:(?:现在|当前)是?)?(?:几点(?:钟|几分)?了?|什么时间)"
    r"|(?:现在的?|当前的?)?时间(?:是几点(?:钟)?了?|是多少)?|报(?:一下|个)?(?:时|时间)"
    r"|能(?:不能)?告诉我(?:现在)?几点(?:钟)?了?吗?")
_WEEK = r"(?:星期|礼拜|周)几"
_TITLE = re.compile(
    r"(?:(?:现在|当前)?(?:正?在)?(?:播放|放)的(?:是)?(?:什么(?:音乐|歌(?:曲)?)?|哪一?首歌?)"
    r"|(?:(?:现在|当前)(?:正?在)?|正?在)(?:播放|放)(?:什么歌|哪一?首歌?)"
    r"|这(?:一?首)?是(?:什么歌|哪一?首歌?)|这首歌(?:叫(?:什么(?:名字)?)|的?歌名是什么)|当前歌名)"
)
_DATE = re.compile(
    rf"(?:(?:今天|今日)是?)?(?:几号|(?:几几年|哪年)?几月几[日号])(?:[，,]?{_WEEK})?"
    r"|(?:今天的?|当前的?)?日期(?:是(?:多少|什么|几号))?")
_STATUS = {
    "播放状态", "当前播放状态", "当前播放状状态", "音乐停了吗", "现在的播放状态", "音乐播放状态", "当前音乐播放状态",
    "音乐在播放吗", "音乐还在播放吗", "现在在播放音乐吗", "现在有音乐在播放吗",
    "还在放歌吗", "音乐暂停了吗", "音乐已经暂停了吗", "音乐还在放吗", "现在在放歌吗",
}
_HELP = {
    "帮助", "语音帮助", "指令帮助", "怎么用", "你会什么", "你会做什么", "你能做什么",
    "你能干什么", "你有什么功能", "你都有哪些功能", "支持哪些指令", "你支持哪些指令",
}


def wants_title(phrase):
    return bool(_TITLE.fullmatch(phrase.removeprefix("请问").lstrip("，,").removesuffix("呢")))


def _number(value):
    """A clock or calendar number between 0 and 59."""
    tens, ones = divmod(value, 10)
    if not tens:
        return _DIGITS[ones]
    return ("" if tens == 1 else _DIGITS[tens]) + "十" + (_DIGITS[ones] if ones else "")


def _clock(now):
    hour = "两" if now.hour == 2 else _number(now.hour)
    minutes = "整"
    if now.minute:
        minutes = ("零" if now.minute < 10 else "") + _number(now.minute) + "分"
    return f"现在是{hour}点{minutes}。"


def _calendar(now, *, weekday_only):
    weekday = "星期" + "一二三四五六日"[now.weekday()]
    if weekday_only:
        return f"今天是{weekday}。"
    year = "".join(_DIGITS[int(digit)] for digit in str(now.year))
    return f"今天是{year}年{_number(now.month)}月{_number(now.day)}日，{weekday}。"


def _help(mode, music_ready):
    reply = "我可以报时、查日期和星期、设置闹钟和倒计时。设置城市后还可以查天气。"
    reply += ("你可以说“播放”加歌名，也可以说“暂停音乐”“下一首”“声音小一点”或“停止播放”。" if music_ready
              else "接入飞牛音乐后，还可以点歌和切歌。")
    if mode == "openclaw":
        reply += "想提问时，请先说“问助手”。"
    elif mode == "model":
        reply += "你也可以直接向我提问。"
    return reply


def answer(phrase, *, player, mode, music_ready, pending=False):
    phrase = re.sub(r"^(?:请问(?:一下)?|请?告诉我|请帮我|请)[，,]?", "", phrase)
    phrase = re.sub(r"[啊呀呢吧]$", "", phrase)
    if phrase in ("你好", "您好", "嗨", "哈喽", "在吗", "你在吗"):
        return "你好，我在。"
    if phrase in ("早安", "早上好", "上午好", "中午好", "下午好", "晚上好", "晚安"):
        return phrase + "。"
    if phrase in _HELP:
        return _help(mode, music_ready)
    if _TIME.fullmatch(phrase):
        return _clock(datetime.now())
    if _DATE.fullmatch(phrase):
        return _calendar(datetime.now(), weekday_only=False)
    # The bundled recognizer sometimes drops the final 几. Require an explicit day then.
    if re.fullmatch(rf"(?:(?:今天|今日)是?)?{_WEEK}|今天是?(?:星期|周|礼拜)", phrase):
        return _calendar(datetime.now(), weekday_only=True)
    if phrase in _STATUS:
        # Ducking during a spoken turn does not count as a user pause. Do not
        # read remote track fields or stale queue entries into the TTS service.
        if player.paused:
            state = "音乐已暂停"
        elif pending:
            state = "正在读取歌曲"
        elif player.song is None:
            return "当前没有播放音乐。"
        else:
            state = "正在播放音乐"
        return state + ("，已静音。" if player.music_level() == "已静音" else "。")
    return None
