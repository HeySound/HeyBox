"""Replay single, uninterrupted Mandarin utterances through the live turn.

macOS Tingting and the bundled KWS, ASR, AEC and TTS run offline. No real
microphone, speaker, music account or chat server is used. Run from repo root.
"""
from contextlib import ExitStack
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np

from heybox import assistant, audio, duplex as duplex_module, local, settings
from heybox.music import Track
from tests.speech_smoke import frames, render

SILENT = bytes(audio.FRAME * 2)


def replay(pcm, *, words=None, duplex=True, mode="model", aec=True):
    config = dict(settings.DEFAULTS, dialog=mode, local_asr=True, local_tts=True,
                  duplex=duplex, aec=aec, music_username="stub", weather_city="广州",
                  wake=words or settings.WORDS)
    reports = []
    with ExitStack() as stack:
        stack.enter_context(patch.object(assistant, "open_devices"))
        music = stack.enter_context(patch.object(settings, "music")).return_value
        tracks = [Track("1", "测试曲目", "测试"), Track("2", "测试曲目二", "测试")]
        for method in ("random_songs", "search", "favorites", "playlist"):
            getattr(music, method).return_value = tracks
        music.download.return_value = audio.wav(bytes(32000))
        session = assistant.LiveAudio(config, lambda *args: reports.append(args), stack)
        harness = session.assistant.harness
        handled = stack.enter_context(patch.object(harness, "handle", wraps=harness.handle))
        stack.enter_context(patch.object(harness.weather, "report", return_value="晴天。"))
        for name in ("reply", "reply_stream"):
            stack.enter_context(patch.object(session.assistant.models, name, return_value="收到。"))
        player, rec = session.player, session.recorder
        source = iter(frames(pcm))
        capture, output = rec.capture(), player.playback()
        next(capture)
        next(output)
        clock_limit = monotonic() + 15
        read = rec.frame

        def cycle():
            if monotonic() > clock_limit:
                raise TimeoutError("Callback stalled")
            output.send(960)
            capture.send(next(source, SILENT))

        def step():
            if rec.q.empty():
                cycle()
            sleep(0.001)  # Let the concurrent model worker run.
            return read()

        def drain(timeout):
            for _ in range(int(timeout * 50)):
                cycle()  # The microphone keeps recording while the cue plays.
                if player.done.is_set():
                    return True
            return False

        def hold(seconds):
            # Real hardware also captures during the old 90 ms settling delay.
            for _ in range(int(seconds * 50)):
                cycle()

        stack.enter_context(patch.object(player.done, "wait", side_effect=drain))
        stack.enter_context(patch.object(duplex_module, "sleep", new=hold))
        stack.enter_context(patch.object(assistant, "sleep", new=hold))
        stack.enter_context(patch.object(rec, "frame", new=step))
        for _ in range(len(pcm) // len(SILENT)):
            if session.wake.feed(step()):
                break
        else:
            return None, "missed", {}
        # Seed a two-track queue using the real player, then count actions for
        # this wake only. Both tracks are silent in-memory fixtures.
        harness._control("random", "")
        music.reset_mock()
        voice = stack.enter_context(patch.object(
            session.assistant.models, "speak_stream", wraps=session.assistant.models.speak_stream))
        level = player.music_level()
        error = session.converse()
        metrics = [item[1] for item in reports if item[0] == "本轮统计"]
        assert handled.call_count <= 1
        text = handled.call_args.args[0] if handled.called else ""
        if error:
            route = "empty"
        elif music.random_songs.called and player.song is not None:
            route = "music"
        elif harness.weather.report.called:
            route = "weather"
        elif any(getattr(session.assistant.models, n).called for n in ("reply", "reply_stream")):
            route = "chat"
        elif player.paused:
            route = "pause"
        elif player.song is None:
            route = "stop"
        elif harness.index == 1 and music.download.called:
            route = "next"
        elif player.music_level() != level:
            route = "volume"
        elif voice.called and "测试曲目" in voice.call_args.args[0]:
            route = "title"
        elif "时间" in text or "几点" in text:
            route = "clock"
        else:
            route = "other"
        return text, route, metrics[0] if metrics else {}


def trimmed(pcm):
    signal = np.frombuffer(pcm, dtype="<i2").astype(float)
    points = np.flatnonzero(np.abs(signal) > 30)
    return pcm[max(0, points[0]-200)*2:(points[-1]+160)*2]


def alignment(folder):
    """Move speech in 20 ms steps across a complete 320 ms KWS chunk."""
    wake = audio.Wake(settings.WORDS, keep_tail=True)
    commands = ("播放音乐", "音乐静音", "暂停", "停止播放", "查询时间",
                "现在几点了", "为什么天空是蓝色的", "下一首")
    for command in commands:
        for word in settings.WORDS:
            sample = render(word + command, folder)
            for offset in range(16):
                wake.reset()
                source = frames(SILENT * offset + sample)
                assert any(wake.feed(f) for f in source), (word, command, offset)
                recorder = audio.Recorder()
                recorder.frame = lambda: next(source, SILENT)
                recorder.prime(wake)
                recorder.need_cue()
                text = local.transcribe_stream(recorder.speech_frames(), cancel=Event())
                assert text == command or (command, text) == ("下一首", "下一首歌"), (
                    word, command, offset, text)
        print(command, "OK", 16 * len(settings.WORDS), flush=True)


def phrasing(folder):
    """Exercise the model and the action, including phrases that must not play."""
    for command, expected in (
        ("播放音乐", "music"), ("我想听音乐", "music"), ("我想听歌", "music"),
        ("放一些音乐", "music"), ("播放一首音乐", "music"), ("播放音乐吧", "music"),
        ("请给我放一首歌曲", "music"), ("随便放点歌", "music"), ("随机播放一首歌", "music"),
        ("放首歌听听", "music"), ("播放一下音乐", "music"),
        ("来首歌", "music"), ("来点音乐", "music"), ("音乐暂停一下", "pause"),
        ("查询时间", "clock"), ("请问现在几点了", "clock"), ("报一下现在的时间", "clock"),
        ("下一首", "next"), ("换首歌", "next"), ("音量小一点", "volume"),
        ("现在播放的是什么", "title"),
        ("不要播放音乐", "chat"), ("播放音乐是什么意思", "chat"),
        ("我想听一个故事", "chat"), ("听音乐有什么好处", "chat"),
    ):
        for word in settings.WORDS:
            text, route, report = replay(render(word + command, folder))
            print(word, command, text, route, flush=True)
            assert route == expected and report["result"] == "已处理", (text, report)
            if expected == "music":
                assert report["route"] == "随机点歌"


def quiet(folder):
    """A wake without a command must not recognize the assistant's own cue."""
    for word in settings.WORDS:
        pcm = render(word, folder)
        for offset in range(16):
            text, route, report = replay(SILENT * offset + pcm)
            assert not text and route == "empty" and report.get("result") == "未收到语音", (
                word, offset, text, route, report)
        print(word, "16 silent windows OK", flush=True)


def run(folder):
    song = trimmed(render("播放音乐", folder))
    for word in settings.WORDS:
        for command, expected in (("播放音乐", "music"), ("现在几点了", "clock"),
                                  ("查询时间", "clock"), ("今天天气怎么样", "weather"),
                                  ("暂停", "pause"), ("停止播放", "stop"),
                                  ("为什么天空是蓝色的", "chat"), ("", "empty")):
            text, route, report = replay(render(word + command, folder))
            print(word + command, text, route, report, flush=True)
            assert route == expected and report
            if not command:
                assert report["result"] == "未收到语音" and not text
            else:
                assert report["result"] == "已处理" and report["prefix_ms"] > 0
        text, route, _ = replay(render(word + "播放音乐", folder), duplex=False, mode="off")
        assert (text, route) == ("播放音乐", "music")
        wake = trimmed(render(word, folder))
        for gap in (150, 500, 1100, 3000):
            pcm = bytes(16000) + wake + bytes(gap * 32) + song + bytes(54000)
            text, route, _ = replay(pcm)
            print(word, gap, text, route, flush=True)
            assert route == "music"
    custom = "你好小星"
    text, route, _ = replay(render(custom + "播放音乐", folder), words=[custom])
    assert (text, route) == ("播放音乐", "music"), (text, route)
    print("Both presets, two-step fallback, half duplex and custom wake OK")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        if sys.argv[1:] == ["--alignment"]:
            alignment(folder)
        elif sys.argv[1:] == ["--phrasing"]:
            phrasing(folder)
        elif sys.argv[1:] == ["--quiet"]:
            quiet(folder)
        else:
            run(folder)
