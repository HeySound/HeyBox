"""Run with python -B -m tests.mic_smoke on macOS with bundled CPU models.
The real mic-test entry point receives only synthetic PCM, via a fake input
callback. No network, real playback, microphone or credentials.
"""
from contextlib import ExitStack, redirect_stdout
import io
import json
import runpy
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from heybox import audio, server, settings
from tests.speech_smoke import render


def exercise(words, data, expected):
    closed = []
    args = json.dumps({"mic": "Synthetic", "wake": words}).encode()
    assert len(data) <= audio.RATE * 16
    samples = data.ljust(audio.RATE * 16, b"\0")
    with ExitStack() as stack:
        stack.enter_context(patch("socket.socket", side_effect=AssertionError))
        stack.enter_context(patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(args))))
        stack.enter_context(patch.object(audio, "devices", return_value={"mic": {"Synthetic": None}}))
        stack.enter_context(patch.object(audio.ma, "PlaybackDevice", side_effect=AssertionError))
        stack.enter_context(patch.object(settings, "load", side_effect=AssertionError))
        mic = stack.enter_context(patch.object(audio.ma, "CaptureDevice")).return_value

        def push(callback):
            for k in range(0, len(samples), 7300):
                callback.send(samples[k:k+7300])

        mic.__enter__.return_value.start.side_effect = push
        mic.__exit__.side_effect = lambda *_: closed.append(True)
        start = monotonic()
        with redirect_stdout(io.StringIO()) as stream:
            runpy.run_module("heybox.mic_check", run_name="__main__")
        elapsed = monotonic() - start
        assert closed == [True]
    messages = [json.loads(row) for row in stream.getvalue().splitlines()]
    final = messages.pop()["finished"]
    assert len(messages) == 41
    assert all(server.valid_mic_reading(row, len(words)) for row in messages + [final])
    assert final["ms"] == 8000 and final["hits"] == expected, final
    if expected:
        assert final["speech_ms"] > 0 and final["peak"] > 0 and final["boosted_hits"], final
    else:
        assert final["peak"] == final["speech_ms"] == final["boosted_hits"] == 0, final
    print("Synthetic 8s", words, "standard", final["hits"], "boost", final["boosted_hits"],
          "CPU pipeline elapsed", round(elapsed, 3), "s")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        for i, phrase in enumerate(settings.WORDS):
            exercise(settings.WORDS, render(phrase, folder), 1 << i)
        exercise(["你好小星"], render("你好小星", folder), 1)
        exercise(settings.WORDS, b"", 0)
