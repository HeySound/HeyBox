"""macOS CPU smoke test using synthetic Mandarin input. No microphone or playback."""
import io
from pathlib import Path
import subprocess
import tempfile
from threading import Event
from time import perf_counter
import wave

from heybox import local
from heybox.audio import FRAME, RATE, wav


def render(text: str, folder: Path) -> bytes:
    path = folder / "speech.aiff"
    subprocess.run(["say", "-v", "Tingting", "-o", str(path), text], check=True)
    return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
                                    "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"])


def check_asr(text: str, pcm: bytes):
    consumed = 0
    updates = []

    def frames():
        nonlocal consumed
        while consumed < len(pcm):
            start = consumed
            consumed += FRAME * 2
            yield pcm[start:consumed].ljust(FRAME * 2, b"\0")

    start = perf_counter()
    result = local.transcribe_stream(frames(), cancel=Event(),
                                     on_partial=lambda value: updates.append((consumed, value)))
    elapsed = perf_counter() - start
    assert updates and updates[0][0] < len(pcm), (text, updates)
    assert result == text == local.transcribe(wav(pcm)), (text, result)
    print(f"{text}  音频 {len(pcm) * 500 / RATE:.0f} ms  首次更新 {updates[0][0] * 500 / RATE:.0f} ms"
          f"  非实时解码 {elapsed * 1000:.1f} ms  中间结果 {[value for _, value in updates]}")


def check_tts():
    start = perf_counter()
    parts = ("请稍等一下，", "今天的天气不错。", "适合出门散步。")
    times = []
    for data in local.speak_stream(iter(parts), cancel=Event()):
        times.append(round((perf_counter() - start) * 1000, 1))
        with wave.open(io.BytesIO(data), "rb") as src:
            assert src.getparams()[:3] == (1, 2, 8000)
            assert any(src.readframes(src.getnframes()))
    assert len(times) == len(parts), times
    print("TTS 分段 WAV 可用时间（累计 ms）", times)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        start = perf_counter()
        local.recognizer()
        print(f"ASR 初始化 {(perf_counter() - start) * 1000:.1f} ms")
        for prompt in ("为什么天空是蓝色的", "播放测试歌曲", "暂停音乐"):
            check_asr(prompt, render(prompt, Path(folder)))
        check_tts()
        check_tts()
