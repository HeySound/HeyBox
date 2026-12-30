"""macOS: python -B -m tests.duplex_ai_smoke. In-memory audio, loopback SSE only."""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import json
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch

from heybox import assistant, audio, settings
from tests.duplex_smoke import BLOCK, SILENCE
from tests.speech_smoke import frames, render
from tests.test_stream_remote import DONE, Handler, SSE, delta

WAKE, INTERRUPT = "你好小飞", "小飞小飞"
FIRST, NEXT = "为什么天空是蓝色的", "太阳从哪里升起"
OPENING = "太阳光经过空气时蓝色的光更容易向各个方向散射。"
PENDING = "这是被打断的上一轮回答。"
ANSWER = "太阳从东方升起。"


def decoded_blocks(packet):
    """Decode the exact local WAV again to compare with the callback, at unity gain."""
    source = audio.Player.decode(packet)
    pcm = bytearray()
    while True:
        try:
            block = source.send(audio.OUTPUT_RATE // 10)
        except StopIteration:
            break
        if not block:
            break
        pcm.extend(block)
    width = BLOCK * 4  # 48 kHz stereo PCM16, 20 ms
    blocks = [bytes(pcm[i:i + width]).ljust(width, b"\0") for i in range(0, len(pcm), width)]
    return [block for block in blocks if any(block)]


def check(folder, *, aec=False, frame_delay=0.002):
    samples = {word: frames(render(word, folder)) for word in (WAKE, FIRST, INTERRUPT, NEXT)}
    heard, queued, closed, interrupted = Event(), Event(), Event(), Event()

    def respond(conn):
        conn.begin(SSE)
        if len(conn.server.calls) == 1:
            conn.wfile.write(delta(OPENING, reasoning_content="不可朗读"))
            # Waiting on the output callback (not on the synthesis request) makes
            # this impossible to pass with a client that buffers the whole turn.
            if not heard.wait(10):
                return
            conn.wfile.write(delta(PENDING))
            queued.set()
            # Leave the first SSE request unfinished until the keyword cancels it.
            conn.connection.settimeout(5)
            if not conn.connection.recv(1):
                closed.set()
        else:
            conn.wfile.write(delta(ANSWER) + DONE)

    with ExitStack() as stack:
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        server.calls, server.respond = [], respond
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        config = dict(settings.DEFAULTS, duplex=True, aec=aec, local_asr=True, local_tts=True,
                      volume=100, dialog="model", stream_chat=True, chat_key="", chat_model="fixture",
                      chat_url=f"http://127.0.0.1:{server.server_port}/v1")
        stack.enter_context(patch.object(assistant, "open_devices"))
        session = assistant.LiveAudio(config, lambda *_: None, stack)
        wake, player, recorder = session.wake, session.player, session.recorder
        models, harness = session.assistant.models, session.assistant.harness
        stack.callback(models.reset)
        commands = stack.enter_context(patch.object(harness, "handle", wraps=harness.handle))
        output, capture = player.playback(), recorder.capture()
        next(output)
        next(capture)
        for frame in samples[WAKE]:
            capture.send(frame)
            if wake.feed(recorder.frame()):
                break
        assert wake.matched == WAKE

        def cue(timeout):
            for _ in range(int(timeout * 50)):
                output.send(BLOCK)
                if player.done.is_set():
                    return True
            return False

        active = None
        pending = iter((samples[FIRST], samples[NEXT]))
        record, read = recorder.speech_frames, recorder.frame
        speak, stop = models.speak_stream, player.interrupt
        spoken, packets, played = [], [], [[], []]
        deadline = monotonic() + 25

        def speech_frames():
            nonlocal active
            active = next(pending)
            try:
                yield from record()
            finally:
                active = None

        def synthesize(text, *, cancel):
            spoken.append(text)
            for packet in speak(text, cancel=cancel):
                packets.append(packet)
                yield packet

        def interrupt():
            assert queued.is_set() and player.prompt is not None
            stop()
            assert player.prompt is None and player.done.is_set()
            interrupted.set()

        def tick():
            if monotonic() >= deadline:
                raise TimeoutError("simulated callbacks stalled")
            block = output.send(BLOCK)
            if any(block):
                played[int(interrupted.is_set())].append(block)
                heard.set()
            if active is not None:
                pcm = next(active)
            else:
                pcm = next(samples[INTERRUPT], SILENCE) if queued.is_set() and not interrupted.is_set() else SILENCE
                sleep(frame_delay)  # The lab can also replay at 20 ms per block.
            capture.send(pcm)
            return read()

        stack.enter_context(patch.object(player.done, "wait", side_effect=cue))
        stack.enter_context(patch.object(player, "interrupt", new=interrupt))
        stack.enter_context(patch.object(models, "speak_stream", new=synthesize))
        stack.enter_context(patch.object(recorder, "speech_frames", new=speech_frames))
        stack.enter_context(patch.object(recorder, "frame", new=tick))
        result = session.converse()
        assert not result, (result, spoken)
        assert interrupted.is_set() and closed.wait(1) and wake.matched == INTERRUPT
        assert [c.args[0] for c in commands.call_args_list] == [FIRST, NEXT]
        old, current = (c.kwargs["cancel"] for c in commands.call_args_list)
        assert old.is_set() and not current.is_set()
        assert len(server.calls) == 2
        for (path, headers, body), question in zip(server.calls, (FIRST, NEXT), strict=True):
            assert path == "/v1/chat/completions" and headers["Accept"] == SSE.split(";")[0]
            request = json.loads(body)
            assert request["stream"] is True and request["model"] == "fixture"
            assert request["messages"][0]["role"] == "system"
            assert request["messages"][1:] == [{"role": "user", "content": question}]
        assert spoken == [OPENING, ANSWER] and len(packets) == 2, spoken
        first, last = map(decoded_blocks, packets)
        assert 0 < len(played[0]) < len(first) and played[0] == first[:len(played[0])]
        assert last and played[1] == last
        assert player.prompt is None and not player.duck and not player.error
        assert not any(output.send(BLOCK))
        print(f"{WAKE} → {FIRST} → 首句已播 {len(played[0])}/{len(first)} 个非静音帧 → "
              f"{INTERRUPT} 中断 SSE → {NEXT} → 新回答 {len(last)} 帧逐帧匹配，无旧上下文")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check(folder)
