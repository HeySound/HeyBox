"""Run the native audio callbacks against miniaudio's null backend only."""
from contextlib import ExitStack
from io import BytesIO
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from heybox import assistant, audio, settings
from heybox.music import Track


def exercise():
    recorder, player = audio.Recorder(), audio.Player(15)
    config = dict(settings.DEFAULTS, speaker="", mic="")
    output = audio.ma.PlaybackDevice
    capture = audio.ma.CaptureDevice
    null = [audio.ma.Backend.NULL]
    opened = []

    def driver(cls, **options):
        if options.get("backends") != null:
            raise RuntimeError("The test requires the null audio backend")
        device = cls(**options)
        opened.append(device.backend)
        return device

    def until_idle():
        deadline = monotonic() + 2
        while not player.output_released:
            recorder.frame(deadline=deadline)
            player.release_idle()

    with ExitStack() as stack:
        stack.enter_context(patch.object(audio, "devices", return_value={"speaker": {}, "mic": {}}))
        stack.enter_context(patch.object(audio, "BACKENDS", null))
        stack.enter_context(patch.object(audio.ma, "PlaybackDevice", lambda **kw: driver(output, **kw)))
        stack.enter_context(patch.object(audio.ma, "CaptureDevice", lambda **kw: driver(capture, **kw)))
        audio.open_devices(stack, config, recorder, player, on_demand=True)
        assert len(opened) == 1 and player.output_released
        assert recorder.frame() == bytes(640)
        for n in range(3):
            player.say(audio.cue())
            assert not player.output_released and len(opened) == n + 2
            until_idle()
        player.play(audio.wav(bytes(32000)))
        player.paused = True
        until_idle()
        assert player.song is not None and len(opened) == 5
        player.resume()
        assert player.finished.wait(3)
        until_idle()
        recorder.flush()
        assert recorder.frame() == bytes(640) and len(opened) == 6
        print("Continuous capture, three prompts, pause, resume and EOF OK", opened)


def speech():
    """Feed joined speech at the driver's pace, starting each turn with no PCM out."""
    from tests.speech_smoke import render

    config = dict(settings.DEFAULTS, speaker="", mic="", volume=15, local_asr=True,
                  local_tts=True, duplex=True, aec=True, dialog="model", music_username="stub")
    reports = []
    capture = audio.Recorder.capture
    sample = BytesIO()

    def synthetic(recorder):
        sink = capture(recorder)
        next(sink)
        while True:
            block = yield
            sink.send(sample.read(len(block)).ljust(len(block), b"\x00"))

    with ExitStack() as stack:
        folder = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.object(audio, "BACKENDS", [audio.ma.Backend.NULL]))
        stack.enter_context(patch.object(audio, "devices", return_value={"speaker": {}, "mic": {}}))
        stack.enter_context(patch.object(audio.Recorder, "capture", synthetic))
        music = stack.enter_context(patch.object(settings, "music")).return_value
        music.random_songs.return_value = [Track("test", "静音", "测试")]
        music.download.return_value = audio.wav(bytes(16000))
        live = assistant.LiveAudio(config, lambda *args: reports.append(args), stack)
        player = live.player
        reply = stack.enter_context(patch.object(live.assistant.models, "reply_stream", return_value="收到。"))
        for phrase, route in (("你好小飞播放音乐", "随机点歌"), ("小飞小飞查询时间", "本地指令"),
                              ("你好小飞为什么天空是蓝色的", "AI 问答")):
            assert player.output_released
            reports.clear()
            live.recorder.flush()
            live.wake.reset()
            sample = BytesIO(render(phrase, folder))
            deadline = monotonic() + 10
            while not live.wake.feed(live.recorder.frame(deadline=deadline)):
                pass
            assert live.converse() == "", reports
            turns = [args[1] for args in reports if args[0] == "本轮统计"]
            assert len(turns) == 1 and turns[0]["route"] == route and turns[0]["result"] == "已处理"
            if route == "随机点歌":
                music.download.assert_called_once()
                assert player.finished.wait(2)
            else:
                assert any(args[0] == "正在回答" for args in reports) and player.done.is_set()
            assert reply.call_count == int(route == "AI 问答")
            deadline = monotonic() + 2
            while not player.output_released:
                live.recorder.frame(deadline=deadline)
                player.release_idle()
            print(phrase, route, "output released", turns[0])


if __name__ == "__main__":
    exercise()
    if sys.argv[1:] == ["--speech"]:
        speech()
