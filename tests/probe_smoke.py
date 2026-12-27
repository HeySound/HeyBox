"""Run with python -B -m tests.probe_smoke and the three bundled CPU models.

The speaker callback feeds a simulated microphone. No real hardware, traffic,
or voice files. Check the real resampler, volume, detector and ASR together.
"""
from collections import deque
from contextlib import ExitStack
from unittest.mock import patch

import numpy as np

from heybox import audio, probe, settings

BLOCK = audio.OUTPUT_RATE * audio.FRAME // audio.RATE


class Output:
    def __init__(self, **kwargs):
        self.nonzero = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def start(self, callback):
        for _ in range(500):
            self.nonzero += bool(any(callback.send(BLOCK)))


def check(word):
    # Simulate 180 ms of hardware buffering and a 48 kHz stereo -> 16 kHz mono return.
    delay = deque([bytes(audio.FRAME * 2)] * 9)
    released = []

    def connect(stack, config, recorder, player):
        playback = player.playback()
        next(playback)
        read = recorder.q.get

        def receive(block=True, timeout=None):
            if not block:
                return read(block=False)
            output = playback.send(BLOCK)
            delay.append(np.frombuffer(output, dtype="<i2")[::6].tobytes())
            return delay.popleft()

        stack.enter_context(patch.object(recorder.q, "get", side_effect=receive))
        stack.callback(released.append, True)

    def reply(question):
        assert released == [True] and question == probe.QUESTION
        return "蓝光更容易被空气分子散射。"

    config = dict(settings.DEFAULTS, mic="mic", speaker="out", dialog="model", wake=[word])
    output = Output()
    with ExitStack() as stack:
        stack.enter_context(patch.object(audio, "open_devices", connect))
        stack.enter_context(patch.object(audio.ma, "PlaybackDevice", return_value=output))
        stack.enter_context(patch.object(audio, "devices", return_value={"speaker": {"out": None}}))
        models = stack.enter_context(patch.object(settings, "models")).return_value
        models.reply.side_effect = reply
        report = probe.run(config)
        models.reply.assert_called_once_with(probe.QUESTION)
    assert report["volume"] == 15 and report["peak"] > 0 and output.nonzero, report
    assert all(flag for flag in report.values() if type(flag) is bool), report
    print(word, "capture", report["capture_ms"], "ms, answer frames", output.nonzero)


if __name__ == "__main__":
    for phrase in settings.WORDS:
        check(phrase)
