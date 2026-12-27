"""One microphone and one output. Idle audio stays inside this process."""
from collections import deque
from contextlib import ExitStack
import io
import math
import os
from pathlib import Path
import queue
import sys
from tempfile import NamedTemporaryFile
import threading
from time import monotonic
import wave

import miniaudio as ma
import numpy as np
import sherpa_onnx
import webrtcvad

from .devices import device_id, devices
from .wakewords import WakeWordError, compile_words
from .volume import Volume

BACKENDS = [ma.Backend.ALSA] if sys.platform.startswith("linux") else None
RATE = 16000
FRAME = 320  # 20 ms of mono, signed 16-bit PCM
MAX_FRAMES = 15 * RATE // FRAME
OUTPUT_RATE = 48000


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


class Wake:
    boost = False  # The fixed-preset acoustic probe always uses the baseline.

    def __init__(self, words, root=Path("models/kws"), *, boost=False):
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
                # A wider search can recover weak phrases but also accepts
                # more near-homophones. Keep the bundled default unless opted in.
                self.engine = sherpa_onnx.KeywordSpotter(
                    **paths, keywords_file=tmp.name, num_threads=1, max_active_paths=8 if boost else 4)
        except WakeWordError as error:
            raise AudioError(str(error)) from None
        except OSError:
            raise AudioError("无法创建唤醒词表，请检查应用临时目录权限") from None
        self.boost = boost
        self.words = frozenset(words)
        self.matched = None
        self.reset()

    def reset(self):
        self.stream = self.engine.create_stream()
        self._peak = 0.0

    def feed(self, frame):
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32)
        if self.boost and samples.size:
            # Only the keyword detector sees this gain. A 20 ms attack and
            # slow release keep peaks below 13500 or leave louder input intact.
            self._peak = max(0.97 * self._peak, float(np.max(np.abs(samples))))
            gain = min(16.0, max(1.0, 13500 / max(1.0, self._peak)))
            np.rint(samples * gain, out=samples)
        self.stream.accept_waveform(RATE, samples / 32768)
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
        self.echo = None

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
        if self.echo is not None:
            self.echo.flush()

    def frame(self, *, deadline=None):
        while len(self.pending) < FRAME * 2:
            remaining = 3 if deadline is None else min(3, deadline - monotonic())
            if remaining <= 0:
                raise TimeoutError
            try:
                self.pending.extend(self.q.get(timeout=remaining))
            except queue.Empty:
                if deadline is not None and monotonic() >= deadline:
                    raise TimeoutError from None
                raise AudioError("麦克风没有返回音频，请检查连接") from None
        frame = bytes(self.pending[:FRAME * 2])
        del self.pending[:FRAME * 2]
        return self.echo.process(frame) if self.echo is not None else frame

    def speech_frames(self):
        """After wake only. Wait for real speech before exposing the pre-roll."""
        vad = webrtcvad.Vad(2)
        lead, chunks = deque(maxlen=15), []
        started = False
        voiced = quiet = 0
        for index in range(MAX_FRAMES):
            frame = self.frame()
            speech = vad.is_speech(frame, RATE)
            if not started:
                lead.append(frame)
                voiced = voiced + 1 if speech else 0
                if voiced >= 3:
                    chunks.extend(lead)
                    started = True
                elif index >= 249:
                    return
            else:
                voiced += int(speech)
                quiet = 0 if speech else quiet + 1
                if chunks:
                    chunks.append(frame)
                    if voiced >= 8:
                        yield from chunks
                        chunks.clear()
                else:
                    yield frame
                if quiet >= 36:
                    return

    def utterance(self):
        pcm = b"".join(self.speech_frames())
        return wav(pcm) if pcm else None


class Player:
    """Decode on demand. A prompt temporarily owns output without losing song position."""
    def __init__(self, volume):
        self.gain = volume / 100
        self.music_volume = Volume(volume)
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.paused = self.duck = False
        self.song = self.prompt = None
        self.finished = threading.Event()
        self.error = None
        self.echo = None

    @staticmethod
    def decode(data):
        try:
            return ma.stream_memory(data, sample_rate=OUTPUT_RATE, nchannels=2)
        except ma.DecodeError:
            raise AudioError("不支持该音频，请使用 MP3、FLAC、WAV 或 Ogg Vorbis") from None

    def play(self, data):
        song = self.decode(data)
        with self.lock:
            self.finished.clear()
            self.song, self.paused = song, False

    def stop(self):
        with self.lock:
            self.finished.clear()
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

    def set_echo(self, echo):
        with self.lock:
            self.echo = echo

    def start_prompt(self, source):
        with self.lock:
            self.done.clear()
            self.prompt = source

    def interrupt(self):
        with self.lock:
            self.prompt = None
            self.done.set()

    def say(self, data):
        self.start_prompt(self.decode(data))
        if not self.done.wait(timeout=3 if len(data) < 8000 else 120):
            self.interrupt()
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
                            if isinstance(exc, StopIteration):
                                self.finished.set()
            if chunk is not None:
                pcm = (np.frombuffer(chunk, dtype="<i2") * gain).astype("<i2").tobytes()
            else:
                pcm = bytes(count * 4)
            output = pcm.ljust(count * 4, b"\0")
            with self.lock:
                if self.echo is not None:
                    self.echo.render(output)
            count = yield output


def device_options(available, selected, *, required=False):
    if (required and not selected) or (selected and selected not in available):
        raise AudioError("找不到已选音频设备，请重新选择")
    return dict(device_id=device_id(available.get(selected)), buffersize_msec=60, backends=BACKENDS)


def open_devices(stack: ExitStack, config, recorder, player):
    available = devices()
    output_options = device_options(available["speaker"], config["speaker"])
    input_options = device_options(available["mic"], config["mic"])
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
