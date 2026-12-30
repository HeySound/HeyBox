"""Private worker pipe for local Mandarin synthesis. Never touches the sound card."""

import atexit
import os
import re
import selectors
import struct
import subprocess
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path

VOICES = {"linxi", "luchuan", "suqing"}
RATE = 24000
LIMIT = 2 * 60 * RATE


class Interrupted(Exception):
    """Not a synthesis failure. Never route an interrupted prompt to a backup."""


def check(cancel):
    if cancel is not None and cancel.is_set():
        raise Interrupted


class Engine:
    def __init__(self, voice, *, reader="q8_0", inspect=False, tuned=False, root=Path("."), timeout=8):
        if voice not in VOICES or reader not in {"q8_0", "q4_1", "rules"}:
            raise ValueError("unknown local voice")
        model = root / "models/mili"
        self.command = [
            (root / "bin/heybox-mili").absolute(),
            model / f"mili-tts-zh/mili-tts-zh-{voice}-q8_0.gguf",
            model / f"mili-yomi-zh/mili-yomi-zh-{reader}.gguf" if reader != "rules" else "-",
        ]
        if inspect:
            self.command.append("--inspect")
        if tuned:
            self.command.append("--heybox")
        self.inspect = inspect
        self.timeout = timeout
        self._gate = threading.Condition()
        self._order = deque()
        self.child = None
        self._last_use = 0.0
        self.calls = self.restarts = self.fallbacks = 0

    def available(self):
        return os.access(self.command[0], os.X_OK) and all(
            Path(p).is_file() for p in self.command[:3] if p != "-"
        )

    def _stop(self):
        p, self.child = self.child, None
        if p is not None:
            p.stdin.close()
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdout.close()

    @contextmanager
    def _turn(self, deadline=None, cancel=None):
        # Taking a plain lock for successive phrases can starve the next turn.
        # Remove a cancelled waiter without touching another turn's pipe.
        ticket = object()
        with self._gate:
            self._order.append(ticket)
        try:
            with self._gate:
                while self._order[0] is not ticket:
                    check(cancel)
                    remaining = None if deadline is None else deadline - time.monotonic()
                    if remaining is not None and remaining <= 0:
                        raise TimeoutError("previous call not finished")
                    self._gate.wait(None if remaining is None else min(0.01, remaining))
                check(cancel)
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("previous call not finished")
            yield
        finally:
            with self._gate:
                if self._order[0] is ticket and self.child is not None:
                    self._last_use = time.monotonic()
                self._order.remove(ticket)
                self._gate.notify_all()

    def close(self):
        with self._turn():
            self._stop()

    def release_idle(self, now):
        """Never queue maintenance ahead of an utterance or cut off an active reply."""
        with self._gate:
            if not self._order and self.child is not None and now - self._last_use >= 120:
                self._stop()

    def _read(self, length, deadline, cancel):
        data = bytearray()
        fd = self.child.stdout.fileno()
        with selectors.DefaultSelector() as poll:
            poll.register(fd, selectors.EVENT_READ)
            while len(data) < length:
                check(cancel)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("synthesis timeout")
                if poll.select(min(remaining, 0.01) if cancel is not None else remaining):
                    chunk = os.read(fd, min(length - len(data), 65536))
                    if not chunk:
                        raise EOFError("no audio")
                    data.extend(chunk)
        return bytes(data)

    def _start(self, deadline, cancel):
        if self.child and self.child.poll() is None:
            return
        self._stop()
        self.restarts += 1
        self.child = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"LANG": "C.UTF-8"},
            close_fds=True,
            bufsize=0,
        )
        if self._read(4, deadline, cancel) != b"HB01":
            raise ValueError("unexpected handshake")

    def load(self):
        with self._turn():
            try:
                self._start(time.monotonic() + self.timeout, None)
            except BaseException:
                self._stop()
                raise

    def request(self, text, cancel=None):
        if not text or len(text) > 300:
            raise ValueError("prompt length out of range")
        request = text.encode("utf-8")
        # On macOS and Linux this short message fits an empty pipe. Only one
        # request can be outstanding and every reply is consumed or discarded.
        check(cancel)
        deadline = time.monotonic() + self.timeout
        with self._turn(deadline, cancel):
            try:
                check(cancel)
                self._start(deadline, cancel)
                check(cancel)
                message = struct.pack("<I", len(request)) + request
                if self.child.stdin.write(message) != len(message):
                    raise IOError("partial write")
                (size,) = struct.unpack("<I", self._read(4, deadline, cancel))
                if not 0 < size <= LIMIT or (not self.inspect and size % 2):
                    raise ValueError("bad response size")
                pcm = self._read(size, deadline, cancel)
                check(cancel)
                self.calls += 1
                return pcm
            except BaseException:
                self._stop()
                raise


_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")
_PRODUCT = re.compile(r"(?<![a-z0-9_./@-])fn(music|os)(?![a-z0-9_./@-])", re.IGNORECASE | re.ASCII)
_ID = re.compile(r"((?:尾号|验证码|取件码|提取码|邮编)(?:为|是)? *)([0-9]{2,12})(?![0-9])")


def prepare(text):
    text = _ID.sub(lambda m: m[1] + m[2].translate(_DIGITS), text)
    # Known Chinese product names only. Keep codes, URLs and foreign voices untouched.
    text = _PRODUCT.sub(lambda m: "飞牛音乐" if m[1].lower() == "music" else "飞牛系统", text)
    return re.sub(
        r"(?<![0-9.])2(?=小时)",
        lambda m: "2" if text[: m.start()].rstrip().endswith("第") else "两",
        text,
    )


def adjust(pcm):
    """Attenuate only. Keep quiet consonants and use no noise gate during speech."""
    import numpy as np

    samples = np.frombuffer(pcm, "<i2")
    # 5 ms windows, -60 dBFS before the worker attenuates by 0.33. Only trim the beginning, never touch interior pauses.
    full = len(samples) // 120
    if not full:
        raise ValueError("no signal")
    # Once the trim limit is reached only the presence of speech matters.
    # Bound the scratch space even when fed a minute of silence.
    windows = samples[: full * 120].reshape(-1, 120)
    for pos in range(0, full, 80):
        block = windows[pos:pos + 80].astype(np.float32)
        np.square(block, out=block)
        match = block.mean(axis=1) >= 11**2
        if match.any():
            start = min(60, max(0, pos + int(match.argmax()) - 9)) * 120
            break
    else:
        raise ValueError("silent output")
    a = samples[start:]
    # The demo voices average about 10-12 dB louder than HeyBox's original voice.
    # A fixed reduction in the worker plus two upper bounds avoids raising quiet speech/noise.
    # Avoid abs(int16(-32768)) overflow. Calculate the energy in a single
    # reusable array, and leave already-quiet speech byte-for-byte intact.
    peak = max(-int(a.min()), int(a.max()))
    if peak <= 1350:
        return pcm[start * 2:]
    power = np.square(a, dtype=np.float32)
    scale = min(1.0, 1350 / max(1, power.mean() ** 0.5), 10500 / peak)
    if scale == 1.0:
        return pcm[start * 2:]
    np.multiply(a, scale, out=power, dtype=np.float32)
    return power.astype("<i2").tobytes()


# The original VITS model remains available locally.
VOICE = "luchuan"
worker = Engine(VOICE, tuned=True)
atexit.register(worker.close)


class Unavailable(Exception):
    """A single phrase failed. Let the caller choose whether fallback is appropriate."""

    def __init__(self, use_backup):
        self.use_backup = use_backup
        super().__init__("speech worker unavailable")


def synthesize(text, cancel=None):
    """Return one complete WAV, or nothing on cancellation. Do not choose a backup here."""
    from .audio import wav

    try:
        check(cancel)
        spoken = prepare(text)
        pcm = adjust(worker.request(spoken, cancel))
        check(cancel)
        return wav(pcm, RATE)
    except Interrupted:
        return b""
    except (OSError, EOFError, ValueError) as error:
        if cancel and cancel.is_set():
            return b""
        raise Unavailable(isinstance(error, (TimeoutError, FileNotFoundError, PermissionError))) from None
