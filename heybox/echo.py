"""Bounded playback reference for WebRTC acoustic echo cancellation on the NAS."""
from threading import Lock

import numpy as np


class EchoCanceller:
    """One processor per open audio pair. All native DSP runs on the capture consumer."""

    # Output uses 48 kHz stereo PCM16. Keep at most 120 ms to bound drift after stalls.
    _limit = 48 * 4 * 120
    # Keep feeding silence for one second after playback to cover delayed sound
    # and the room's decay. Each capture frame lasts 20 ms.
    _tail = 50

    def __init__(self, *, delay_ms=60):
        self._buf = bytearray()
        self._lock = Lock()
        self._remaining = 0
        self._quiet = 0
        self._processor = None
        try:
            from pywebrtc_audio import AudioProcessor
            self._processor = AudioProcessor(sample_rate=16000, echo_cancellation=True,
                                             stream_delay_ms=delay_ms, noise_suppression=False,
                                             auto_gain_control=False)
        except (ImportError, OSError, RuntimeError, ValueError):
            # Source installs without a matching wheel can still use the microphone.
            pass

    @property
    def active(self):
        return self._processor is not None

    def render(self, pcm):
        # Called by miniaudio. Never do inference or wait for a capture operation here.
        if not self.active or not pcm or len(pcm) % 4:
            return
        with self._lock:
            if self.active:
                self._buf.extend(pcm[-self._limit:])
                if len(self._buf) > self._limit:
                    del self._buf[:-self._limit]

    def process(self, frame):
        proc = self._processor
        if proc is None or len(frame) != 640:
            return frame
        with self._lock:
            n = min(len(self._buf), 3840)
            ref = self._buf[:n]
            del self._buf[:n]
        # When our speaker is idle, even an all-zero WebRTC reference alters
        # weak syllables. Pass the original microphone samples through unchanged.
        if ref and ref.count(0) != len(ref):
            self._remaining = self._tail
        elif self._remaining:
            self._remaining -= 1
        else:
            self._quiet = 0
            return frame
        # Mix both channels and average each 3 input samples in wider precision.
        # Zero-pad an underrun instead of replaying an old reference.
        far = np.frombuffer(ref.ljust(3840, b'\0'), dtype='<i2').reshape(320, 6)
        far = far.mean(axis=1, dtype=np.float32).astype(np.int16)
        near = np.frombuffer(frame, dtype='<i2').copy()
        # A cue can induce filter noise even when capture is digitally silent.
        # Keep training the filter and allow 40 ms for buffered near-end speech
        # before discarding a synthetic transient. Never gate normal soft speech.
        self._quiet = self._quiet + 1 if near.min() >= -4 and near.max() <= 4 else 0
        try:
            clean = proc.process(near, far)
            if clean.shape == (320,) and clean.dtype == np.int16:
                return frame if self._quiet > 2 else clean.tobytes()
        except (RuntimeError, ValueError, OSError):
            pass
        self.close()
        return frame

    def flush(self):
        """Drop references for discarded microphone frames, keeping the trained filter."""
        with self._lock:
            self._buf.clear()

    def close(self):
        with self._lock:
            self._processor = None
            self._buf.clear()
            self._remaining = 0
            self._quiet = 0
