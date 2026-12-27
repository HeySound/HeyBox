"""Bounded, capture-only local wake check. Stdout carries aggregate numbers, never PCM."""
import json
import math
import signal
import sys
from time import monotonic

import numpy as np

from . import audio

SECONDS = 8
FRAMES = SECONDS * audio.RATE // audio.FRAME
FRAME_MS = audio.FRAME * 1000 // audio.RATE
TICK = 10


class MissingInput(audio.AudioError):
    pass


class Measurement:
    def __init__(self, words):
        self.words = words
        self.standard = audio.Wake(words)
        self.boosted = audio.Wake(words, boost=True)
        self.vad = audio.webrtcvad.Vad(2)
        self.peak = self.energy = self.count = self.speech = self.window = self.clips = 0
        self.hits = self.boosted_hits = 0

    def detect(self, frame):
        if self.standard.feed(frame):
            self.hits |= 1 << self.words.index(self.standard.matched)
        if self.boosted.feed(frame):
            self.boosted_hits |= 1 << self.words.index(self.boosted.matched)

    def feed(self, frame):
        data = np.frombuffer(frame, "<i2").astype(np.int64)
        peak = int(np.max(np.abs(data)))
        self.peak = max(self.peak, peak)
        self.window = max(self.window, peak)
        self.energy += int(data @ data)
        self.clips += int(peak >= 32760)
        self.count += 1
        self.speech += int(self.vad.is_speech(frame, audio.RATE))
        self.detect(frame)

    def stats(self):
        reading = dict(ms=self.count * FRAME_MS, peak=self.peak, level=self.window,
                       rms=math.isqrt(self.energy // max(1, self.count * audio.FRAME)),
                       speech_ms=self.speech * FRAME_MS, clipped_ms=self.clips * FRAME_MS,
                       hits=self.hits, boosted_hits=self.boosted_hits)
        self.window = 0
        return reading


def check(config, progress, *, arm_timeout=None):
    try:
        options = audio.device_options(audio.devices()["mic"], config["mic"], required=True)
    except audio.AudioError:
        raise MissingInput from None
    measurement = Measurement(config["wake"])
    recorder = audio.Recorder()
    feed = recorder.capture()
    next(feed)
    # No player, ASR, conversation, network client or file containing recorded speech.
    with audio.ma.CaptureDevice(sample_rate=audio.RATE, nchannels=1, **options) as mic:
        # The parent has a separate watchdog. This one also bounds a native
        # callback that stops responding or an orphaned capture helper.
        if arm_timeout:
            arm_timeout(SECONDS + 1)
        deadline = monotonic() + SECONDS
        mic.start(feed)
        progress(measurement.stats())
        while measurement.count < FRAMES and monotonic() < deadline:
            try:
                frame = recorder.frame(deadline=deadline)
            except TimeoutError:
                break
            measurement.feed(frame)
            if measurement.count % TICK == 0:
                progress(measurement.stats())
    recorder.flush()
    if not measurement.count:
        raise audio.AudioError("无音频帧")
    # Only flush the spotter after closing the capture device. Never count
    # the lookahead padding as speech, level, or real recording time.
    for _ in range(40):
        measurement.detect(bytes(audio.FRAME * 2))
    return measurement.stats()


def emit(status):
    print(json.dumps(status), flush=True)


if __name__ == "__main__":
    try:
        # The parent sends only the selected mic and local wake configuration.
        args = json.loads(sys.stdin.buffer.read(16384))
        signal.alarm(8)
        report = check(args, emit, arm_timeout=signal.alarm)
        signal.alarm(0)
        emit({"finished": report})
    except MissingInput:
        sys.exit(3)
    except (audio.AudioError, OSError, audio.ma.MiniaudioError, ValueError):
        sys.exit(2)
