"""macOS test using synthetic speech. Never opens the microphone or audio output."""
from contextlib import ExitStack
import io
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
import wave

from heybox import assistant, audio, settings
from heybox.music import Track


def render(text, folder, *, voice="Tingting", rate=None):
    path = Path(folder) / "voice.aiff"
    speed = [] if rate is None else ["-r", str(rate)]
    subprocess.run(["say", "-v", voice, *speed, "-o", str(path), text], check=True)
    pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-ar", "16000",
                                   "-ac", "1", "-f", "s16le", "pipe:1"])
    return bytes(16000) + pcm + bytes(48000)


def frames(data):
    for i in range(0, len(data), 640):
        yield data[i:i + 640].ljust(640, b"\x00")


def test(folder):
    # Include actual speech and silence, before and after the waking phrase.
    custom = "你好小星"
    both = settings.WORDS
    samples_by_word = {w: render(w, folder) for w in both + [custom, "你好小盒", "书架旁边有一盏台灯"]}
    for enabled in [both, [custom], both + [custom]]:
        wake = audio.Wake(enabled)
        for word, pcm in samples_by_word.items():
            wake.reset()
            found = any(wake.feed(f) for f in frames(pcm))
            assert found == (word in enabled), (enabled, word, found)
            if found:
                assert wake.matched == word, wake.matched
        print("Wake set OK", enabled)
    player, rec = audio.Player(35), audio.Recorder()
    samples = player.playback()
    next(samples)

    def drain(timeout):
        for _ in range(int(timeout * 50)):
            output = samples.send(960)
            assert len(output) == 3840
            if player.done.is_set():
                return True
        return False

    def turn(phrase):
        sequence = frames(render(phrase, folder))
        with patch.object(rec, "frame", side_effect=sequence):
            error = box.turn(rec)
        assert not error, error
        print(phrase, "OK")

    with ExitStack() as stack:
        bridge = stack.enter_context(patch.object(settings, "music")).return_value
        bridge.search.return_value = [Track("1", "测试歌曲", "测试歌手")]
        bridge.download.return_value = audio.wav(bytes(16000))
        box = assistant.Assistant(dict(settings.DEFAULTS, music_username="stub", weather_city="广州"), player,
                                  lambda *_: None)
        reply = stack.enter_context(patch.object(box.models, "reply", return_value="你好，我是小飞。"))
        speak = stack.enter_context(patch.object(box.models, "speak", wraps=box.models.speak))
        stack.enter_context(patch.object(player.done, "wait", side_effect=drain))
        turn("播放测试歌曲")
        bridge.search.assert_called_once_with("测试歌曲")
        assert player.song
        turn("音量调到百分之三十")
        assert player.music_level() == "30%", player.music_level()
        turn("再小一点")
        assert player.music_level() == "20%", player.music_level()
        turn("暂停音乐")
        assert player.paused
        turn("现在几点了")
        assert "点" in speak.call_args.args[0], speak.call_args
        turn("今天星期几")
        assert "星期" in speak.call_args.args[0], speak.call_args
        turn("当前播放状态")
        assert "暂停" in speak.call_args.args[0], speak.call_args
        turn("为什么天空是蓝色的")
        turn("音乐声音大一点")
        assert player.music_level() == "30%"
        turn("音乐声音小一点")
        assert player.music_level() == "20%"
        turn("音乐静音")
        assert player.music_level() == "已静音"
        turn("取消静音")
        assert player.music_level() == "20%"
        turn("终止播放")
        assert not player.song and not box.harness.tracks
        bridge.favorites.return_value = bridge.search.return_value
        turn("播放我的收藏")
        bridge.favorites.assert_called_once()
        turn("半小时后停歌")
        assert box.harness.timers.sleep
        turn("停止播放")
        assert not player.song and not box.harness.timers.sleep
        turn("设置五分钟倒计时")
        assert box.harness.timers.countdown
        turn("明天早上八点叫我起床")
        assert box.harness.timers.alarm.hour == 8
        with patch.object(box.harness.weather, "report", return_value="广州明天小雨。") as weather:
            turn("今天天气怎么样")
            weather.assert_called_once_with("", "今天")
            turn("明天广州会下雨吗")
            weather.assert_called_with("广州", "明天")
        bridge.random_songs.return_value = bridge.search.return_value
        turn("随便放点音乐")
        bridge.random_songs.assert_called_once()
        turn("暂停音乐")
        reply.assert_not_called()
        assert player.paused
        box = assistant.Assistant(dict(settings.DEFAULTS, dialog="model"), player, lambda *_: None)
        reply = stack.enter_context(patch.object(box.models, "reply", return_value="你好，我是小飞。"))
        speak = stack.enter_context(patch.object(box.models, "speak", wraps=box.models.speak))
        turn("为什么天空是蓝色的")
        reply.assert_called_once_with("为什么天空是蓝色的")
        speak.assert_called_once_with("你好，我是小飞。")
        assert player.paused
        with patch.object(settings, "agent") as gateway:
            gateway.return_value.reply.return_value = "**声波**是机械波。"
            box = assistant.Assistant(dict(settings.DEFAULTS, dialog="openclaw"), player,
                                      lambda *_: None)
            turn("问助手为什么天空是蓝色的")
            gateway.return_value.reply.assert_called_once_with("为什么天空是蓝色的")
            assert player.paused
        with wave.open(io.BytesIO(box.models.speak("你好，我是小飞。"))) as f:
            expected = 24000 if box.models.local_voice == "luchuan" else 8000
            assert f.getframerate() == expected and any(f.readframes(f.getnframes()))
    print("Local speech OK. Simulated chat, music provider and sound card.")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        test(folder)
