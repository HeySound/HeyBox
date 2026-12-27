"""Bounded playback reference for WebRTC acoustic echo cancellation on the NAS."""
from threading import Lock

import numpy as np


class EchoCanceller:
    """One processor per open audio pair. All native DSP runs on the capture consumer."""

    # Output uses 48 kHz stereo PCM16. Keep at most 120 ms to bound drift after stalls.
    _limit = 48 * 4 * 120

    def __init__(self, *, delay_ms=60):
        self._buf = bytearray()
        self._lock = Lock()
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
        # Mix both channels and average each 3 input samples in wider precision.
        # Zero-pad an underrun instead of replaying an old reference.
        far = np.frombuffer(ref.ljust(3840, b'\0'), dtype='<i2').reshape(320, 6)
        far = far.mean(axis=1, dtype=np.float32).astype(np.int16)
        near = np.frombuffer(frame, dtype='<i2').copy()
        try:
            clean = proc.process(near, far)
            if clean.shape == (320,) and clean.dtype == np.int16:
                return clean.tobytes()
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
