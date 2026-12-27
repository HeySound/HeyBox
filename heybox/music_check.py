"""Non-persistent library diagnostic. The only optional device is the selected output."""
from contextlib import closing
import json
import sys
import threading
from time import monotonic, sleep

from . import audio, settings
from .music import MusicError, MusicTimeout


def _clip(data):
    # Decode in the same format as the voice player. Never decode a whole album into RAM.
    pcm = bytearray()
    with closing(audio.Player.decode(data)) as stream:
        for _ in range(3 * audio.OUTPUT_RATE // 1200):
            try:
                block = stream.send(1200)
            except StopIteration:
                break
            if not block:
                break
            pcm.extend(bytes(block))
    return bytes(pcm[:3 * audio.OUTPUT_RATE * 4])


def _preview(config, pcm):
    choice = config["speaker"]
    if not choice:
        raise MusicError("请先选择试听音箱")
    outputs = audio.devices()["speaker"]
    if choice not in outputs:
        raise MusicError("找不到已选音箱")
    # A private Player, never the live worker or the system mixer.
    player = audio.Player(min(config["volume"], 10))
    done = threading.Event()

    def blocks():
        n = yield b""
        pos = 0
        while pos < len(pcm):
            chunk = pcm[pos:pos + 4 * n]
            pos += len(chunk)
            n = yield chunk
        done.set()

    source = blocks()
    next(source)
    player.song = source
    with audio.ma.PlaybackDevice(sample_rate=audio.OUTPUT_RATE, nchannels=2,
                                 device_id=audio.device_id(outputs[choice]),
                                 buffersize_msec=60, backends=audio.BACKENDS) as device:
        feed = player.playback()
        next(feed)
        device.start(feed)
        if not done.wait(5) or player.error:
            return False
        sleep(0.15)  # Drain the output buffer.
        return True


def check(config, play=False):
    client = settings.music(config)
    started = monotonic()
    result = dict(found=False, searched=False, decoded=False, seconds=0, played=False)

    def catalog(operation, *args):
        # One extra read for the whole diagnostic, leaving time for stream and output.
        # Never repeat a login, stream transfer or audio output.
        try:
            return operation(*args)
        except MusicTimeout:
            if result.get("retried") or monotonic() - started > 14:
                raise
            result["retried"] = True
        return operation(*args)

    client.ping()
    tracks = catalog(client.random_songs)
    if not tracks:
        return result
    result["found"] = True
    track = tracks[0]
    result["searched"] = any(item.id == track.id for item in catalog(client.search, track.title))
    data = client.download(track)
    if play and monotonic() - started > 55:
        raise MusicError("读取时间过长，已取消试听，音箱未打开")
    try:
        pcm = _clip(data)
    except (audio.AudioError, audio.ma.MiniaudioError, audio.ma.DecodeError):
        return result
    if pcm:
        result.update(decoded=True, seconds=len(pcm) / (4 * audio.OUTPUT_RATE))
        if play:
            try:
                result["played"] = _preview(config, pcm)
            except (OSError, ValueError, audio.ma.MiniaudioError):
                pass
    return result


if __name__ == "__main__":
    try:
        cfg = settings.load()
        preview = sys.argv[1:] == ["--preview"]
        if preview:
            cfg["speaker"] = sys.stdin.buffer.read(2048).decode()
        report = check(cfg, play=preview)
    except MusicError as error:
        report = {"error": str(error)}
    print(json.dumps(report))
