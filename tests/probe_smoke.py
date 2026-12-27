"""Run with python -B -m tests.probe_smoke and the three bundled CPU models.

The speaker callback feeds a simulated microphone. No real hardware, traffic,
or voice files. Check the real resampler, volume, detector and ASR together.
"""
from collections import deque
from contextlib import ExitStack, redirect_stdout
import io
import json
import runpy
from unittest.mock import patch

import numpy as np

from heybox import audio, settings

BLOCK = audio.OUTPUT_RATE * audio.FRAME // audio.RATE
QUESTION = "为什么天空是蓝色的"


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
        assert released == [True] and question == QUESTION
        return "蓝光更容易被空气分子散射。"

    config = dict(settings.DEFAULTS, mic="mic", speaker="out", dialog="model", wake=[word])
    output = Output()
    with ExitStack() as stack:
        stack.enter_context(patch.object(audio, "open_devices", connect))
        stack.enter_context(patch.object(audio.ma, "PlaybackDevice", return_value=output))
        stack.enter_context(patch.object(audio, "devices", return_value={"speaker": {"out": None}}))
        models = stack.enter_context(patch.object(settings, "models")).return_value
        models.reply.side_effect = reply
        stack.enter_context(patch.object(settings, "load", return_value=config))
        # Run the actual module entry point, including the native device alarm.
        with redirect_stdout(io.StringIO()) as stream:
            runpy.run_module("heybox.probe", run_name="__main__")
        report = json.loads(stream.getvalue())
        models.reply.assert_called_once_with(QUESTION)
    assert report["volume"] == 15 and report["peak"] > 0 and output.nonzero, report
    assert all(flag for key, flag in report.items() if type(flag) is bool
               and key not in ("rechecked", "aligned_wake", "aligned_question")), report
    assert abs(report["lag_ms"] - 180) <= 2 and not report["rechecked"], report
    print(word, "capture", report["capture_ms"], "ms, answer frames", output.nonzero)


def check_weak_return():
    from heybox import probe

    detector = probe._PresetWake()
    for word in settings.WORDS:
        sample = probe._sample(detector, [word], {})
        x = np.frombuffer(sample[1], dtype="<i2").astype(np.float64)
        weak = np.rint(218 * x / np.max(np.abs(x))).astype("<i2").tobytes()
        for ms in range(0, 361, 60):
            pcm = bytes(32 * ms) + weak + bytes(32 * (480 - ms))
            flags = dict(stimulus_played=True, capture_complete=True)
            probe._diagnose(pcm, sample, detector, flags)
            assert flags["reference_found"] and flags["lag_ms"] == ms, flags
            assert flags["peak"] == 218, flags
            if flags.get("rechecked"):
                assert flags["aligned_wake"] and flags["aligned_question"], flags
            else:
                assert flags["acoustic_wake"] and flags["acoustic_question"], flags
        print(word, "synthetic peak 218, seven delays OK")


if __name__ == "__main__":
    for phrase in settings.WORDS:
        check(phrase)
    check_weak_return()
