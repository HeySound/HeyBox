"""One microphone and one output. Idle audio stays inside this process."""
from collections import deque
from contextlib import ExitStack, contextmanager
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
# The bundled KWS Zipformer produces one result every 320 ms. The final
# token is aligned to its *onset*, not the end of the spoken syllable.
LOOKBACK = 24  # 480 ms, 15 KiB of PCM16 per local session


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


_CUE_BASIS = np.exp((2j * math.pi * 860 / RATE) * np.arange(FRAME)).astype(np.complex64)
_CUE_POLE = 2 * math.cos(2 * math.pi * 860 / RATE)


def _cue_only(frame):
    """Reject a narrow 860 Hz feedback tone, preserving speech mixed with it."""
    x = np.frombuffer(frame, dtype="<i2").astype(np.float32)
    power = float(x @ x)
    if not power:
        return False
    fraction = 2 * abs(x @ _CUE_BASIS) ** 2 / (FRAME * power)
    if fraction > 0.78:
        return True
    # A fade or partial first/last frame has lower whole-frame coherence.
    # Check the tone's sample recurrence, not just its volume or duration.
    residual = x[2:] - _CUE_POLE * x[1:-1] + x[:-2]
    return fraction > 0.06 and float(residual @ residual) < 0.035**2 * power


class Wake:
    boost = False  # The fixed-preset acoustic probe always uses the baseline.
    keep_tail = False

    def __init__(self, words, root=Path("models/kws"), *, boost=False, keep_tail=False):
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
        self.keep_tail = keep_tail
        self.words = frozenset(words)
        self.matched = None
        self.reset()

    def reset(self):
        self.stream = self.engine.create_stream()
        self._peak = 0.0
        self._recent = deque(maxlen=LOOKBACK if self.keep_tail else 0)
        self._tail = ()
        self._ticks = 0

    def take_tail(self):
        """Hand the end of a confirmed wake to exactly one local command."""
        frames, self._tail = self._tail, ()
        return frames

    def _command_tail(self, timestamps):
        if not timestamps or not math.isfinite(timestamps[-1]) or timestamps[-1] < 0:
            return ()
        # sherpa resets its segment clock after long silence without exposing
        # start_time in Python. Resets occur on a chunk boundary. With this
        # model and one trailing blank the last token is 280..580 ms old.
        # Unwrap within that one chunk, never relative to total uptime.
        age = self._ticks - round(timestamps[-1] * RATE / FRAME)
        if age < 0:
            return ()
        if age >= 14:
            age = 14 + (age - 14) % 16
        # Inspect the end of the final vowel after its first 80 ms. Leave
        # one more 20 ms frame out if it is still prominent relative to the
        # following audio. A fixed longer cut also erases weak consonants.
        count = min(LOOKBACK, age - 4)
        if count < 3 or len(self._recent) < count:
            return ()
        tail = tuple(self._recent)[-count:]
        pcm = np.frombuffer(b"".join(tail), dtype="<i2").astype(np.float32)
        power = (pcm.reshape(-1, FRAME) ** 2).mean(axis=1)
        peak = power.max()
        if power[0] < 0.04 * peak and power[1] > 0.25 * peak:
            return tail  # A quiet onset directly followed by a strong vowel.
        # A voiced onset (e.g. 来) can grow straight out of the final vowel
        # of the wake word. Keep 20 ms more when energy is already rising.
        rising = power[0] < power[1] < power[2] and power[2] > 1.25 * power[0]
        return tail[2 if power[0] > 0.25 * peak and not rising else 1:]

    def feed(self, frame):
        if self.keep_tail:
            self._recent.append(frame)
            self._ticks += 1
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
            if self.keep_tail:
                # The first read consumes a hit. Obtain text and timestamps
                # together from the native result rather than reading twice.
                hit = self.engine.keyword_spotter.get_result(self.stream)
                result = hit.keyword.strip()
            else:
                result = self.engine.get_result(self.stream)
            if result:
                tail = self._command_tail(hit.timestamps) if self.keep_tail else ()
                self.reset()
                self.matched = result if result in self.words else None
                if self.matched:
                    self._tail = tail
                return self.matched is not None
        return False


class Recorder:
    def __init__(self):
        self.q = queue.Queue(maxsize=60)
        self.pending = bytearray()
        self.echo = None
        self._prefix = None
        self._prompt = False
        self._voiced_tail = 0
        self.prefix_ms = 0

    def prime(self, wake):
        self.prefix_ms = 0
        self._voiced_tail = 0
        self._prefix = wake.take_tail()

    def need_cue(self):
        """Avoid speaking over a command already in progress."""
        last = (self._prefix or ())[-5:]
        vad = webrtcvad.Vad(2)
        active = [vad.is_speech(f, RATE) and int(np.abs(
            np.frombuffer(f, dtype="<i2").astype(np.int32)).max()) >= 100 for f in last]
        self._prompt = sum(active[-4:]) < 3
        self._voiced_tail = 0 if self._prompt else sum(active)
        return self._prompt

    def capture(self):
        while True:
            chunk = yield
            try:
                self.q.put_nowait(bytes(chunk))
            except queue.Full:
                pass  # Never block the audio thread during inference or playback.

    def flush(self):
        self._prefix = None
        self._prompt = False
        self._voiced_tail = 0
        self.prefix_ms = 0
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
        prefix, self._prefix = self._prefix, None
        prompted, self._prompt = self._prompt, False
        prior_voice, self._voiced_tail = self._voiced_tail, 0
        lead = deque(prefix or (), maxlen=15 + len(prefix or ()))
        chunks = []
        started = False
        voiced = quiet = 0
        for index in range(MAX_FRAMES - len(lead) - (8 if prefix is not None else 0)):
            frame = self.frame()
            if prompted and index < 18 and _cue_only(frame):
                frame = bytes(FRAME * 2)
            speech = vad.is_speech(frame, RATE)
            if not started:
                if index == 15 and prefix is not None:
                    # A delayed second step only needs the normal 300 ms
                    # onset buffer. Drop the old wake, even after a long tail.
                    lead = deque(lead, maxlen=15)
                lead.append(frame)
                voiced = voiced + 1 if speech else 0
                if voiced >= 3:
                    # A short command can straddle the KWS result. Count up
                    # to 100 ms of speech only if the next 60 ms also speak.
                    if index == 2:
                        voiced += prior_voice
                    self.prefix_ms = 20 * min(len(prefix or ()), max(0, len(lead) - index - 1))
                    # Provide left context to the streaming model without
                    # retaining the wake phrase or adding wall-clock delay.
                    if prefix is not None and index < 15:
                        chunks.extend([bytes(FRAME * 2)] * 8)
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
                    if prefix is not None and chunks and index < 249:
                        # A momentary sound is not the user's command. Keep
                        # the original five-second deadline for actual speech.
                        chunks.clear()
                        lead = deque(maxlen=15)
                        self.prefix_ms = 0
                        started = False
                        vad = webrtcvad.Vad(2)
                        voiced = quiet = 0
                        continue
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
        self.selection = None
        self.finished = threading.Event()
        self.error = None
        self.echo = None
        # Driver start/stop may synchronously invoke or join playback(). Never
        # hold the callback lock across either operation.
        self._driver = threading.Lock()
        self._speaker = None
        self._output = None
        self._idle_since = None

    def attach(self, stack, speaker):
        """Bind a live session to a device name, not an exclusive PCM handle."""
        self._speaker = speaker
        stack.callback(self.detach)
        if self.song is not None and not self.paused:
            # Verify the new route during a live music handover, while ducked.
            with self._playing():
                pass

    def detach(self):
        with self._driver:
            self._speaker = None
            self._close_output()

    @property
    def output_released(self):
        return self._speaker is not None and self._output is None

    def _close_output(self):
        output, self._output = self._output, None
        self._idle_since = None
        if output is not None:
            output.close()

    @contextmanager
    def _playing(self):
        with self._driver:
            if self._speaker is not None and self._output is None:
                try:
                    # Re-resolve USB names after hotplug. Never substitute the
                    # system default for a selected speaker that disappeared.
                    options = device_options(devices()["speaker"], self._speaker)
                    with ExitStack() as pending:
                        output = pending.enter_context(ma.PlaybackDevice(
                            sample_rate=OUTPUT_RATE, nchannels=2, **options))
                        _start_output(output, self)
                        self._output = pending.pop_all()
                except (ma.MiniaudioError, OSError):
                    raise AudioError("音箱被占用或不可用，请停止其他应用播放后重试") from None
            self._idle_since = None
            with self.lock:
                yield

    def release_idle(self):
        """Called by the session owner, never by the audio callback."""
        with self._driver:
            if self._output is None:
                return
            with self.lock:
                idle = self.prompt is None and (self.song is None or self.paused)
            if not idle:
                self._idle_since = None
            elif self._idle_since is None:
                self._idle_since = monotonic()
            elif monotonic() - self._idle_since >= 0.30:
                # Drain the last hardware buffers before releasing the PCM.
                self._close_output()

    @staticmethod
    def decode(data):
        try:
            return ma.stream_memory(data, sample_rate=OUTPUT_RATE, nchannels=2)
        except ma.DecodeError:
            raise AudioError("不支持该音频，请使用 MP3、FLAC、WAV 或 Ogg Vorbis") from None

    def play(self, data):
        song = self.decode(data)
        with self._playing():
            self.finished.clear()
            self.song, self.paused = song, False
            # Identify the live decoder without retaining its stream or track
            # metadata in the worker that reports device status.
            self.selection = object()
            return self.selection

    def resume(self):
        if self.song is None:
            self.paused = False  # A queued download opens output when it arrives.
            return
        with self._playing():
            self.paused = False

    def stop(self):
        with self.lock:
            self.finished.clear()
            self.song, self.paused = None, False
            self.selection = None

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
        with self._playing():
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
                            self.selection = None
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


def _start_output(output, player):
    ready = threading.Event()
    playback = player.playback(ready)
    next(playback)
    output.start(playback)
    if not ready.wait(timeout=2):
        raise AudioError("音箱没有请求音频，请检查连接和权限")


def open_devices(stack: ExitStack, config, recorder, player, *, on_demand=False):
    available = devices()
    output_options = device_options(available["speaker"], config["speaker"])
    input_options = device_options(available["mic"], config["mic"])
    if not on_demand:
        output = stack.enter_context(ma.PlaybackDevice(
            sample_rate=OUTPUT_RATE, nchannels=2, **output_options))
    mic = stack.enter_context(ma.CaptureDevice(
        sample_rate=RATE, nchannels=1, **input_options))
    if on_demand:
        player.attach(stack, config["speaker"])
    else:
        # Acoustic self-test requires verified playback before capture starts.
        _start_output(output, player)
    capture = recorder.capture()
    next(capture)
    mic.start(capture)
