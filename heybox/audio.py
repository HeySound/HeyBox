"""One microphone and one output. Idle audio stays inside this process."""
from collections import defaultdict, deque
from contextlib import ExitStack
import io
import math
import os
from pathlib import Path
import queue
import sys
from tempfile import NamedTemporaryFile
import threading
import wave

import miniaudio as ma
import numpy as np
import sherpa_onnx
import webrtcvad

from .wakewords import WakeWordError, compile_words
from .volume import Volume

RATE = 16000
FRAME = 320  # 20 ms of mono, signed 16-bit PCM
OUTPUT_RATE = 48000
BACKENDS = [ma.Backend.ALSA] if sys.platform.startswith("linux") else None


class AudioError(RuntimeError):
    pass


def wav(pcm, rate=RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(pcm)
    return buf.getvalue()


def cue(freq=860):
    t = np.arange(0, 0.095, 1 / RATE)
    tone = np.sin(2 * math.pi * freq * t) * np.hanning(len(t))
    return wav((tone * 7500).astype("<i2").tobytes())


def devices():
    info = ma.Devices(backends=BACKENDS)

    def named(items):
        names = defaultdict(int)
        result = {}
        for item in items:
            name = item["name"]
            names[name] += 1
            suffix = "" if names[name] == 1 else f" ({names[name]})"
            result[name + suffix] = item["id"]
        return result

    return {"mic": named(info.get_captures()), "speaker": named(info.get_playbacks())}


class Wake:
    def __init__(self, words, root=Path("models/kws")):
        paths = {name: str(root / (name + ".onnx")) for name in ("encoder", "decoder", "joiner")}
        paths["tokens"] = str(root / "tokens.txt")
        if not all(Path(p).is_file() for p in paths.values()):
            raise AudioError("缺少唤醒模型，请检查应用包")
        if isinstance(words, str):
            words = [words]
        try:
            keywords = compile_words(words, root / "tokens.txt")
            # sherpa reads the file once during construction. Never edit the package
            # or keep disabled phrases in the decoding graph.
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.getenv("TRIM_PKGTMP"),
                                    prefix="heybox-kws-") as tmp:
                tmp.write(keywords)
                tmp.flush()
                self.engine = sherpa_onnx.KeywordSpotter(
                    **paths, keywords_file=tmp.name, num_threads=1)
        except WakeWordError as error:
            raise AudioError(str(error)) from None
        except OSError:
            raise AudioError("无法创建唤醒词表，请检查应用临时目录权限") from None
        self.words = frozenset(words)
        self.matched = None
        self.reset()

    def reset(self):
        self.stream = self.engine.create_stream()

    def feed(self, frame):
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32768
        self.stream.accept_waveform(RATE, samples)
        while self.engine.is_ready(self.stream):
            self.engine.decode_stream(self.stream)
            result = self.engine.get_result(self.stream)
            if result:
                self.reset()
                self.matched = result if result in self.words else None
                return self.matched is not None
        return False


class Recorder:
    def __init__(self):
        self.q = queue.Queue(maxsize=60)
        self.pending = bytearray()

    def capture(self):
        while True:
            chunk = yield
            try:
                self.q.put_nowait(bytes(chunk))
            except queue.Full:
                pass  # Never block the audio thread during inference or playback.

    def flush(self):
        self.pending.clear()
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def frame(self):
        while len(self.pending) < FRAME * 2:
            try:
                self.pending.extend(self.q.get(timeout=3))
            except queue.Empty:
                raise AudioError("麦克风没有返回音频，请检查连接") from None
        frame = bytes(self.pending[:FRAME * 2])
        del self.pending[:FRAME * 2]
        return frame

    def utterance(self):
        vad = webrtcvad.Vad(2)
        lead, chunks = deque(maxlen=15), []
        voiced = quiet = 0
        for index in range(750):
            frame = self.frame()
            speech = vad.is_speech(frame, RATE)
            if not chunks:
                lead.append(frame)
                voiced = voiced + 1 if speech else 0
                if voiced >= 3:
                    chunks.extend(lead)
                elif index >= 249:
                    return None
            else:
                chunks.append(frame)
                voiced += int(speech)
                quiet = 0 if speech else quiet + 1
                if quiet >= 36:
                    break
        return wav(b"".join(chunks)) if voiced >= 8 else None


class Player:
    """Decode on demand. A prompt temporarily owns output without losing song position."""
    def __init__(self, volume):
        self.gain = volume / 100
        self.music_volume = Volume(volume)
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.paused = self.duck = False
        self.song = self.prompt = None
        self.error = None

    @staticmethod
    def decode(data):
        try:
            return ma.stream_memory(data, sample_rate=OUTPUT_RATE, nchannels=2)
        except ma.DecodeError:
            raise AudioError("不支持该音频，请使用 MP3、FLAC、WAV 或 Ogg Vorbis") from None

    def play(self, data):
        song = self.decode(data)
        with self.lock:
            self.song, self.paused = song, False

    def stop(self):
        with self.lock:
            self.song, self.paused = None, False

    def adjust_music(self, command):
        with self.lock:
            self.music_volume.apply(command)
            if self.music_volume.limited:
                return f"一次最多调高二十，已调到百分之{self.music_volume.level}。"

    def set_volume(self, level):
        """An explicit panel volume change sets both output levels together."""
        with self.lock:
            self.music_volume = Volume(level)
            self.gain = self.music_volume.gain

    def music_level(self):
        with self.lock:
            volume = self.music_volume
            return "已静音" if volume.muted else f"{volume.level}%"

    def say(self, data):
        source = self.decode(data)
        with self.lock:
            self.done.clear()
            self.prompt = source
        if not self.done.wait(timeout=3 if len(data) < 8000 else 120):
            with self.lock:
                self.prompt = None
            raise AudioError("音箱输出超时")

    def playback(self, ready=None):
        count = yield b""
        if ready is not None:
            ready.set()  # The driver requested its first block, beyond generator priming.
        while True:
            chunk = None
            with self.lock:
                source = self.prompt or (None if self.paused or self.duck else self.song)
                if source:
                    gain = self.gain if source is self.prompt else self.music_volume.gain
                    try:
                        chunk = source.send(count)
                    except (StopIteration, ma.DecodeError, ma.MiniaudioError) as exc:
                        if not isinstance(exc, StopIteration):
                            self.error = "音频解码中断"
                        if source is self.prompt:
                            self.prompt = None
                            self.done.set()
                        else:
                            self.song = None
            if chunk is not None:
                pcm = (np.frombuffer(chunk, dtype="<i2") * gain).astype("<i2").tobytes()
            else:
                pcm = bytes(count * 4)
            count = yield pcm.ljust(count * 4, b"\0")


def open_devices(stack: ExitStack, config, recorder, player):
    available = devices()

    def options(name):
        selected = config[name]
        if selected and selected not in available[name]:
            raise AudioError("找不到已选音频设备，请重新选择")
        return dict(device_id=available[name].get(selected), buffersize_msec=60, backends=BACKENDS)

    output_options, input_options = options("speaker"), options("mic")
    output = stack.enter_context(ma.PlaybackDevice(
        sample_rate=OUTPUT_RATE, nchannels=2, **output_options))
    mic = stack.enter_context(ma.CaptureDevice(
        sample_rate=RATE, nchannels=1, **input_options))
    ready = threading.Event()
    playback = player.playback(ready)
    next(playback)
    output.start(playback)
    if not ready.wait(timeout=2):
        raise AudioError("音箱没有请求音频，请检查连接和权限")
    capture = recorder.capture()
    next(capture)
    mic.start(capture)
