"""Compare Mandarin routing on a fixed development set, using silent services.

Run python -B -m tests.voice_survey on macOS with Tingting, ffmpeg and the
bundled models. This is a diagnostic survey, not a held-out accuracy estimate.
Use --variants to check additional voices and speaking rates separately,
or --isolated to feed each command to ASR without a wake word. --bundled
uses the three local models and the 21 wake_eval speaker IDs. Compare
--bundled --boost (enhanced wake) or --bundled --isolated (ASR only).
--alternatives tests other phrasings using the same 21 bundled voices.
The stricter, smaller release regression lives in tests.joined_smoke.
"""
import argparse
from collections import Counter
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from heybox import settings
from tests.joined_smoke import render, replay
from tests.speech_smoke import frames


CASES = {
    "随机点歌": (
        "来首歌", "播放一首音乐", "帮我放点儿音乐", "播放音乐吧", "我想听音乐", "我想听歌",
        "请给我放一首歌曲", "放一些音乐", "播放一下音乐", "放点歌听听", "放首歌听听",
        "随便放点歌", "随机播放一首歌", "播放音乐", "来点音乐", "我想听一首歌", "放点音乐吧",
    ),
    "音乐控制": (
        "换首歌", "音乐暂停一下", "继续播放音乐", "关闭音乐", "音乐暂停",
        "音乐继续", "下一首", "暂停", "音量小一点",
    ),
    "曲库点歌": ("播放我的收藏", "播放测试歌曲", "播放轻音乐"),
    "本地指令": (
        "现在几点钟", "报一下现在的时间", "现在是什么时间", "请问现在几点了", "查询时间",
        "帮我查询时间", "现在几点了", "请问现在的时间", "设置三分钟倒计时", "音乐已经暂停了吗",
    ),
    "AI 问答": (
        "不要播放音乐", "播放音乐是什么意思", "为什么天空是蓝色的", "放一下手机会缓解眼疲劳吗",
        "为什么夏天会这么热", "来首古诗", "我想听一个故事", "听音乐有什么好处",
    ),
    "天气": ("今天的天气怎么样",),
    "歌名": ("现在播放的是什么",),
}


def measure(samples):
    total = matched = verbatim = 0
    for category, phrases in CASES.items():
        errors = 0
        for command in phrases:
            for word in settings.WORDS:
                text, action, stats = replay(samples(word, command))
                route = "歌名" if action == "title" else stats.get("route", action)
                total += 1
                verbatim += int(text == command)
                if route == category and stats.get("result") == "已处理":
                    matched += 1
                else:
                    errors += 1
                    print("未匹配", word, command, "→", text, route, stats.get("result"), flush=True)
        count = len(phrases) * len(settings.WORDS)
        print(category, f"{count-errors}/{count}", flush=True)
    print(f"预期处理路径 {matched}/{total}，逐字一致 {verbatim}/{total}", flush=True)


# These are stress tests, not equivalent to different human speakers. Score the
# actual side effect, not just the transcript or the generic music-control path.
VOICES = (
    ("Tingting", 150), ("Tingting", 210),
    ("Eddy (中文（中国大陆）)", None), ("Flo (中文（中国大陆）)", None),
    ("Reed (中文（中国大陆）)", None), ("Meijia", None),
)
VARIANTS = {
    "播放音乐": "music", "来首歌": "music", "我想听歌": "music",
    "现在几点了": "clock", "查询时间": "clock", "今天天气怎么样": "weather",
    "下一首": "next", "暂停音乐": "pause", "停止播放": "stop",
    "音量小一点": "volume", "为什么天空是蓝色的": "chat", "不要播放音乐": "chat",
}
BUNDLED = {k: VARIANTS[k] for k in (
    "播放音乐", "查询时间", "今天天气怎么样", "下一首", "暂停音乐", "不要播放音乐", "为什么天空是蓝色的",
)}
ALTERNATIVES = {
    "现在几点了": "clock", "现在几点": "clock", "播放一首音乐": "music", "放点音乐": "music",
    "换一首歌": "next", "换首歌": "next", "暂停播放": "pause", "音乐暂停": "pause", "停止播放": "stop",
}


def variations(samples, voices=VOICES, commands=VARIANTS):
    total = correct = missed = wrong_music = 0
    hits, misses = Counter(), Counter()
    for voice, rate in voices:
        ok = 0
        for command, expected in commands.items():
            for word in settings.WORDS:
                text, action, stats = replay(samples(voice, rate, word, command))
                total += 1
                missed += int(action == "missed")
                misses[command] += int(action == "missed")
                if action == expected and stats.get("result") == "已处理":
                    correct += 1
                    ok += 1
                    hits[command] += 1
                else:
                    if expected == "chat" and stats.get("route") in ("随机点歌", "曲库点歌", "音乐控制"):
                        wrong_music += 1
                    print("未匹配", word, command, "→", text, action, stats.get("route"), flush=True)
        print(voice, rate or "默认", f"{ok}/{len(commands) * len(settings.WORDS)}", flush=True)
    count = len(voices) * len(settings.WORDS)
    for command in commands:
        print(command, f"预期动作 {hits[command]}/{count}，未唤醒 {misses[command]}")
    print(f"预期动作 {correct}/{total}，未唤醒 {missed}，问答误触音乐 {wrong_music}", flush=True)


def isolated(samples, voices=VOICES, commands=VARIANTS):
    from heybox.local import transcribe_stream
    from heybox.models import ModelError
    hits, empty = Counter(), Counter()
    for voice, rate in voices:
        equal = 0
        for command in commands:
            pcm = samples(voice, rate, "", command)
            try:
                text = transcribe_stream(frames(pcm), cancel=Event())
            except ModelError as exc:
                # An empty transcript is an incorrect example, not a reason
                # to discard the remaining voices. Infrastructure errors fail.
                if str(exc) != "没有识别到指令，请再试一次":
                    raise
                empty[command] += 1
                text = ""
            equal += int(text == command)
            hits[command] += int(text == command)
            if text != command:
                print(command, "→", text or "（无转写）")
        print(voice, rate or "默认", f"单句逐字一致 {equal}/{len(commands)}", flush=True)
    for command in commands:
        print(command, f"逐字一致 {hits[command]}/{len(voices)}，无转写 {empty[command]}")
    print(f"合计逐字一致 {sum(hits.values())}/{len(voices) * len(commands)}，无转写 {sum(empty.values())}")


def bundled(evaluate, commands):
    from heybox import probe
    tts = probe._stimulus_tts()

    def fixture(sid, rate, word, command):
        return bytes(16000) + probe._render(tts, word + command, sid) + bytes(48000)

    evaluate(fixture, [(sid, None) for sid in range(3, 168, 8)], commands)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--variants", action="store_true")
    group.add_argument("--bundled", action="store_true")
    group.add_argument("--alternatives", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--isolated", action="store_true")
    mode.add_argument("--boost", action="store_true")
    options = parser.parse_args()
    evaluate = isolated if options.isolated else variations
    with TemporaryDirectory() as directory, patch.dict(settings.DEFAULTS, wake_boost=options.boost):
        if options.bundled or options.alternatives:
            bundled(evaluate, ALTERNATIVES if options.alternatives else BUNDLED)
        elif options.isolated or options.variants:
            evaluate(lambda v, r, word, cmd: render(word + cmd, directory, voice=v, rate=r))
        else:
            measure(lambda word, command: render(word + command, directory))
