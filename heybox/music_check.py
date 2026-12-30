"""Non-persistent library diagnostic. The only optional device is the selected output."""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import re
import sys
import wave
from time import monotonic, perf_counter_ns, sleep

import numpy as np

from . import audio, mixer, settings
from .models import ModelError
from .music import CatalogReads, MusicError

_ALSA = Path("/proc/asound")
_BLOCK = audio.OUTPUT_RATE // 40  # 25 ms
_PREVIEW_BYTES = 3 * audio.OUTPUT_RATE * 4


def _clip(data, seconds=3):
    # Decode in the same format as the voice player. Never decode a whole album into RAM.
    pcm = bytearray()
    with closing(audio.Player.decode(data)) as stream:
        for _ in range(seconds * audio.OUTPUT_RATE // _BLOCK):
            try:
                block = stream.send(_BLOCK)
            except StopIteration:
                break
            if not block:
                break
            pcm.extend(bytes(block))
    return bytes(pcm[:seconds * audio.OUTPUT_RATE * 4])


def _audible_clip(pcm, volume):
    # Require 100 ms of signal above about -54 dBFS RMS after the preview gain.
    # Either channel counts. A silent lead-in, a click or dither alone won't do.
    size = 4 * _BLOCK
    count = len(pcm) // size
    if count >= 4:
        samples = np.frombuffer(pcm, "<i2", count=count * 2 * _BLOCK).reshape(count, _BLOCK, 2)
        scaled = np.trunc(samples.astype(np.float32) * (volume / 100))
        loud = (np.mean(np.square(scaled), axis=1) >= 64 ** 2).any(axis=1)
        starts = np.flatnonzero(loud[:-3] & loud[1:-2] & loud[2:-1] & loud[3:])
        if starts.size:
            # Keep a short lead-in and a full three seconds if available.
            start = max(0, min((int(starts[0]) - 4) * size, len(pcm) - _PREVIEW_BYTES))
            return pcm[start:start + _PREVIEW_BYTES]
    raise MusicError("歌曲开头音量过低，未试听，请换一首或测试提示音")


def _output(config):
    choice = config["speaker"]
    if not choice:
        raise MusicError("请先选择试听音箱")
    outputs = audio.devices()["speaker"]
    if choice not in outputs:
        raise MusicError("找不到已选音箱")
    return outputs[choice]


def _observe(pcm_dir, pointers, report):
    # Only observe the chosen playback PCM, in the main thread, never in the callback.
    try:
        for path in pcm_dir.glob("sub[0-9]*/status"):
            text = path.read_text(errors="replace")
            owner = re.search(r"owner_pid\s*:\s*(\d+)", text)
            if owner and int(owner[1]) != os.getpid():
                continue
            if not re.search(r"state\s*:\s*RUNNING\b", text):
                continue
            report["pcm_active"] = True
            pointer = re.search(r"hw_ptr\s*:\s*(\d+)", text)
            if pointer and pointers.setdefault(path, pointer[1]) != pointer[1]:
                report["hw_moved"] = True
    except OSError:
        pass  # Missing or restricted procfs provides no hardware evidence.


def _play(output, pcm, volume, report=None, pcm_dir=None):
    player = audio.Player(volume)

    def blocks():
        n = yield b""
        pos = 0
        while pos < len(pcm):
            chunk = pcm[pos:pos + 4 * n]
            pos += len(chunk)
            n = yield chunk

    def measured():
        feed = player.playback()
        next(feed)
        count = yield b""
        while True:
            chunk = feed.send(count)
            if report is not None and not player.finished.is_set():
                frames = np.frombuffer(chunk, "<i2").reshape(-1, 2)
                report["peak"] = max(report["peak"], int(np.abs(frames.astype(np.int32)).max(initial=0)))
                report["frames"] += int(np.count_nonzero(np.any(frames, axis=1)))
            count = yield chunk

    player.song = blocks()
    next(player.song)
    with audio.ma.PlaybackDevice(sample_rate=audio.OUTPUT_RATE, nchannels=2,
                                 device_id=audio.device_id(output),
                                 buffersize_msec=60, backends=audio.BACKENDS) as device:
        feed = measured()
        next(feed)
        device.start(feed)
        if pcm_dir is not None:
            pointers = {}
            deadline = monotonic() + 5
            while monotonic() < deadline:
                _observe(pcm_dir, pointers, report)
                if player.finished.wait(0.08):
                    break
        else:
            player.finished.wait(5)
        if not player.finished.is_set() or player.error:
            return False
        sleep(0.2)  # Allow for three 60 ms playback periods.
        return True


def _preview(config, pcm):
    output = _output(config)
    volume = min(config["volume"], 10)
    return _play(output, _audible_clip(pcm, volume), volume)


def _chimes():
    rate = audio.OUTPUT_RATE
    samples = np.zeros(rate * 16 // 10, dtype="<i2")
    t = np.arange(rate * 6 // 10) / rate
    fade = np.sin(np.clip(np.minimum(t, t[-1] - t) / 0.06, 0, 1) * np.pi / 2) ** 2
    for start, frequency in ((rate // 10, 520), (9 * rate // 10, 720)):
        samples[start:start + len(t)] = 28000 * fade * np.sin(2 * np.pi * frequency * t)
    return np.repeat(samples, 2).tobytes()


def _fixed_speech(voice):
    """No submitted text, provider credentials or implicit voice fallback."""
    text = "你好，我是小飞。现在测试音箱。"
    if voice == "luchuan":
        from . import mili
        try:
            return mili.synthesize(text)
        except mili.Unavailable:
            raise MusicError("陆川合成失败，本次未播放。日常回答可自动改用原声。") from None
    if voice != "vits":
        raise MusicError("请先选择内置音色")
    from . import local
    return local.speak(text)


def check_synthesis(voice):
    """Run in a fresh process. Never open an audio device or read saved settings."""
    start = perf_counter_ns()
    sample = _fixed_speech(voice)
    elapsed = (perf_counter_ns() - start) // 1_000_000
    with wave.open(io.BytesIO(sample), "rb") as stream:
        rate = stream.getframerate()
        frames = stream.getnframes()
        if (stream.getnchannels() != 1 or stream.getsampwidth() != 2 or
                rate != (24000 if voice == "luchuan" else 8000) or not rate // 2 <= frames <= 10 * rate):
            raise MusicError("合成结果格式异常")
        pcm = stream.readframes(frames)
    if len(pcm) != 2 * frames or np.max(np.abs(np.frombuffer(pcm, "<i2").astype(np.int32))) < 64:
        raise MusicError("本地合成音量过低")
    return dict(voice=voice, rate=rate, duration_ms=frames * 1000 // rate, elapsed_ms=elapsed)


def _voice_sample(voice="vits"):
    """Fixed local speech, preceded by a soft chime for outputs slow to unmute."""
    rate = audio.OUTPUT_RATE
    lead = _chimes()[:4 * rate * 3 // 4]
    # Attenuate the first chime and keep a short pause before speech.
    lead = (np.frombuffer(lead, "<i2") // 3).astype("<i2").tobytes()
    pcm = _clip(_fixed_speech(voice), 4)
    samples = np.frombuffer(pcm[:4 * rate * 15 // 4], "<i2").astype(np.float32)
    peak = np.abs(samples).max(initial=0)
    if peak < 64:
        raise MusicError("本地合成音量过低，未播放")
    samples *= 26000 / peak
    n = min(rate // 50, len(samples) // 2)
    samples[-2 * n:] *= np.repeat(np.linspace(1, 0, n), 2)
    return lead + samples.astype("<i2").tobytes()


def tone(config, *, voice_limit=None):
    """Local chimes or fixed speech. Never open a microphone or ask a service."""
    report = dict(played=False, peak=0, frames=0, pcm_active=False, hw_moved=False,
                  mixer_mute=None, mixer_percent=None)
    try:
        output = _output(config)
        pcm_dir = None
        route = mixer.ROUTE.fullmatch(output) if isinstance(output, str) else None
        if route:
            pcm_dir = _ALSA / route[1] / ("pcm" + route[2] + "p")
            values = mixer.levels(mixer.read_card(route[1]), "speaker")
            report.update(mixer_mute=values["muted"], mixer_percent=values["percent"])
        if voice_limit is not None:
            if type(voice_limit) is not int or voice_limit not in (15, 30, 50):
                raise MusicError("试听音量无效")
            pcm, limit = _voice_sample(config.get("local_voice", "vits")), voice_limit
        else:
            pcm, limit = _chimes(), 15
        complete = _play(output, pcm, min(config["volume"], limit), report, pcm_dir)
        report["played"] = complete and report["frames"] > 0
    except (ModelError, audio.AudioError, audio.ma.DecodeError):
        raise MusicError("本地合成失败，请检查内置语音模型") from None
    except (OSError, ValueError, audio.ma.MiniaudioError):
        raise MusicError("无法打开试听音箱，请检查设备连接和占用情况") from None
    return report


def check(config, play=False):
    client = settings.music(config)
    catalog = CatalogReads(client, clock=monotonic, window=14)
    timings = {}
    result = dict(found=False, searched=False, decoded=False, seconds=0, played=False, timings_ms=timings)

    def measure(stage, operation, *args):
        before = perf_counter_ns()
        try:
            return operation(*args)
        finally:
            timings[stage] = (perf_counter_ns() - before) // 1_000_000
            if catalog.retried and not result.get("retried"):
                result.update(retried=True, retry_stage=stage)

    measure("session", client.ping)
    tracks = measure("list", catalog.read, "random_songs")
    if not tracks:
        return result
    result["found"] = True
    track = tracks[0]
    matches = measure("search", catalog.read, "search", track.title)
    result["searched"] = any(item.id == track.id for item in matches)
    data = measure("download", client.download, track)
    if play and monotonic() - catalog.started > 55:
        raise MusicError("读取时间过长，已取消试听，音箱未打开")
    try:
        pcm = measure("decode", _clip, data, 12 if play else 3)
    except (audio.AudioError, audio.ma.MiniaudioError, audio.ma.DecodeError):
        return result
    if pcm:
        result.update(decoded=True, seconds=min(len(pcm), _PREVIEW_BYTES) / (4 * audio.OUTPUT_RATE))
        if play:
            try:
                result["played"] = _preview(config, pcm)
            except (OSError, ValueError, audio.ma.MiniaudioError):
                pass
    return result


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--synthesis"]:
            report = check_synthesis(sys.stdin.buffer.read(16).decode("ascii"))
        elif sys.argv[1:] == ["--voice"]:
            cfg = json.loads(sys.stdin.buffer.read(8192))
            report = tone(cfg, voice_limit=cfg["limit"])
        else:
            cfg = settings.load()
            preview = sys.argv[1:] == ["--preview"]
            chime = sys.argv[1:] == ["--tone"]
            if preview or chime:
                cfg["speaker"] = sys.stdin.buffer.read(2048).decode()
            report = tone(cfg) if chime else check(cfg, play=preview)
    except MusicError as error:
        report = {"error": str(error)}
    print(json.dumps(report))
