"""Run with python -m tests.duplex_smoke on macOS. No hardware or network.

Drive the 20 ms capture and playback callbacks using synthetic speech and the
bundled CPU models. This exercises keyword interruption, not room acoustics.
"""
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from heybox import assistant, audio, settings
from tests.speech_smoke import frames, render

SILENCE = bytes(audio.FRAME * 2)
BLOCK = audio.OUTPUT_RATE * audio.FRAME // audio.RATE


def check(folder, *, joined=False, aec=False, frame_delay=0.002):
    first, replacement = "你能做什么", "音乐静音"
    initial, interrupt = "你好小飞", "小飞小飞"
    samples = {text: frames(render(text, folder)) for text in (initial, first, interrupt, replacement)}
    if joined:
        samples[interrupt] = samples[replacement] = frames(render(interrupt + replacement, folder))
    config = dict(settings.DEFAULTS, duplex=True, aec=aec, local_asr=True, local_tts=True, dialog="off")
    with ExitStack() as stack:
        stack.enter_context(patch.object(assistant, "open_devices"))
        reports = []
        session = assistant.LiveAudio(config, lambda *args: reports.append(args), stack)
        wake, player, recorder = session.wake, session.player, session.recorder
        output, capture = player.playback(), recorder.capture()
        next(output)
        next(capture)
        handle = session.assistant.harness.handle
        commands = stack.enter_context(patch.object(session.assistant.harness, "handle", wraps=handle))
        assert any(wake.feed(frame) for frame in samples[initial]) and wake.matched == initial

        def cue(timeout):
            for _ in range(int(timeout * 50)):
                output.send(BLOCK)
                if player.done.is_set():
                    return True
            return False

        pending = iter((samples[first], samples[replacement]))
        original_frame, record = recorder.frame, recorder.speech_frames
        active = None
        audible = 0
        deadline = monotonic() + 30

        def speech_frames():
            nonlocal active
            active = next(pending)
            try:
                yield from record()
            finally:
                active = None

        def tick():
            nonlocal audible
            if monotonic() >= deadline:
                raise TimeoutError("simulated callback stalled")
            if active is not None:
                pcm = next(active)
            else:
                # Advance the microphone and speaker in lockstep. Start the
                # second wake phrase only once a real TTS block was rendered.
                if any(output.send(BLOCK)):
                    audible += 1
                pcm = next(samples[interrupt], SILENCE) if audible else SILENCE
                sleep(frame_delay)  # The lab can also replay at 20 ms per block.
            capture.send(pcm)
            return original_frame()

        stack.enter_context(patch.object(player.done, "wait", side_effect=cue))
        stack.enter_context(patch.object(recorder, "speech_frames", new=speech_frames))
        stack.enter_context(patch.object(recorder, "frame", new=tick))
        result = session.converse()
        assert result == "", result
        dispatched = [call.args[0] for call in commands.call_args_list]
        assert dispatched == [first, replacement], (dispatched, audible, wake.matched, reports[-3:])
        tokens = [call.kwargs["cancel"] for call in commands.call_args_list]
        assert audible and wake.matched == interrupt
        assert tokens[0].is_set() and not tokens[1].is_set()
        assert player.music_level() == "已静音" and not player.duck and player.prompt is None
        stats = [event[1] for event in reports if event[0] == "本轮统计"]
        assert [item["result"] for item in stats] == ["已打断", "已处理"]
        if joined:
            assert stats[-1]["prefix_ms"] > 0
        print(f"{initial} → {first} → 播报 {audible} 个非静音帧 → {interrupt} 打断 → {replacement}，连说={joined}，通过")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check(folder)
        check(folder, joined=True)
