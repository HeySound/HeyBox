"""Replay identical prompts across all 16 wake chunk phases and the local ASR boundary."""

from tempfile import TemporaryDirectory
from unittest.mock import patch
from threading import Event

import miniaudio as ma
import numpy as np

from heybox import audio, local, mili, settings, skills
from heybox.echo import EchoCanceller
from heybox.models import ModelError
from heybox.duplex import _sentences
from tests import duplex_ai_smoke, duplex_smoke
from tests.speech_smoke import frames, render

SIZE = audio.FRAME * 260

SILENCE = bytes(640)
COMMANDS = (("小飞小飞", "音乐静音"), ("你好小飞", "现在几点了"))


def synthesize(voice, text):
    model = settings.models(dict(settings.DEFAULTS, local_tts=True, local_voice=voice))
    parts = [
        ma.decode(wav, sample_rate=48000, nchannels=2).samples.tobytes()
        for sentence in _sentences(text, settings.WORDS)
        for wav in model.speak_stream(sentence, cancel=Event())
    ]
    signal = np.frombuffer(b"".join(parts), "<i2").reshape(-1, 2).mean(axis=1)
    return np.pad(signal, (0, max(SIZE * 3 - len(signal), 0)))[: SIZE * 3]


def dispatch(wake, reference, delay, phrase, bridge, samples):
    wait, command = phrase
    capture = audio.Recorder()
    proc = EchoCanceller()
    assert proc.active
    capture.echo = proc
    mic = capture.capture()
    next(mic)
    input_frames = frames(samples)
    wake.reset()
    try:
        for _ in range(delay):
            assert not wake.feed(SILENCE)
        proc.monitor_wake(True)
        for index, far in enumerate(reference):
            proc.render(far)
            mic.send(next(input_frames, SILENCE))
            if wake.feed(capture.frame()):
                at = index
                break
        else:
            return dict(wake=False, correct=False)
        assert wake.matched == wait
        proc.monitor_wake(False, interrupted=bridge)
        capture.prime(wake)
        cue = capture.need_cue()
        read = capture.frame

        def tick():
            mic.send(next(input_frames, SILENCE))
            return read()

        capture.frame = tick
        try:
            text = local.transcribe_stream(capture.speech_frames(), cancel=Event())
        except ModelError as error:
            if str(error) != "没有识别到指令，请再试一次":
                raise
            text = ""
        return dict(wake=True, correct=text == command, at=at, prefix=capture.prefix_ms, cue=cue)
    finally:
        proc.close()


def sweep(folder):
    samples = {phrase: render("".join(phrase), folder) for phrase in COMMANDS}
    wake = audio.Wake(settings.WORDS, keep_tail=True)
    for voice in ("vits", "luchuan"):
        before = mili.worker.fallbacks
        far = synthesize(voice, skills._help("off", False)) * 0.35
        assert mili.worker.fallbacks == before
        signal = np.repeat(far.astype("<i2"), 2).reshape(-1, 1920)
        start = np.flatnonzero(signal.any(axis=1))[0]
        reference = [row.tobytes() for row in signal[start:]]
        for phrase in COMMANDS:
            for offset in range(16):
                a, b = (dispatch(wake, reference, offset, phrase, bridge, samples[phrase])
                        for bridge in (False, True))
                assert (a["wake"], a.get("at")) == (b["wake"], b.get("at"))
                yield dict(voice=voice, command=phrase[1], offset=offset, control=a, bridge=b)


def summary(folder):
    counts = {}
    for row in sweep(folder):
        bucket = counts.setdefault(row["voice"], dict(total=0, wake=0, before=0, after=0, regressions=0))
        bucket["total"] += 1
        bucket["wake"] += row["bridge"]["wake"]
        bucket["before"] += row["control"]["correct"]
        bucket["after"] += row["bridge"]["correct"]
        bucket["regressions"] += row["control"]["correct"] and not row["bridge"]["correct"]
    assert all(b["total"] == 32 for b in counts.values())
    return counts


def interruptions(folder):
    """Check both configured engines with and without an active echo canceller."""
    for voice in ("vits", "luchuan"):
        for aec in (True, False):
            with patch.dict(settings.DEFAULTS, local_voice=voice):
                for call, kwargs in (
                    (duplex_ai_smoke.check, {}),
                    (duplex_smoke.check, {"joined": False}),
                    (duplex_smoke.check, {"joined": True}),
                ):
                    calls, backups = mili.worker.calls, mili.worker.fallbacks
                    call(folder, aec=aec, frame_delay=0.020, **kwargs)
                    assert (mili.worker.calls > calls) == (voice == "luchuan" and aec)
                    assert mili.worker.fallbacks == backups
            print("Passed", voice, "AEC", aec, "SSE and both wake styles", flush=True)


if __name__ == "__main__":
    assert mili.worker.available(), "Install a native worker and both models first"
    with TemporaryDirectory() as folder:
        totals = summary(folder)
        print(totals, flush=True)
        assert all(result["after"] > 0 and not result["regressions"] for result in totals.values())
        interruptions(folder)
