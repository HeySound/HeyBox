"""Chinese CPU inference. Load each model once, inside the audio worker."""
from collections.abc import Callable, Generator, Iterable, Iterator
from functools import lru_cache
import io
from pathlib import Path
from threading import Event, Lock
from time import monotonic
import wave

import numpy as np
import sherpa_onnx as sherpa

from .audio import RATE, wav
from .models import ModelError

_tts_lock = Lock()
_vits_used = 0.0


def files(kind, names):
    paths = [Path("models", kind, name) for name in names]
    if not all(p.is_file() for p in paths):
        raise ModelError("缺少内置语音模型，请检查应用包")
    return [str(p) for p in paths]


@lru_cache(maxsize=1)
def recognizer():
    tokens, encoder, decoder, joiner = files(
        "asr", ("tokens.txt", "encoder.onnx", "decoder.onnx", "joiner.onnx"))
    return sherpa.OnlineRecognizer.from_transducer(
        tokens=tokens, encoder=encoder, decoder=decoder, joiner=joiner,
        decoding_method="modified_beam_search", hotwords_score=1.5,
        hotwords_file=str(Path(__file__).with_name("commands.txt")),
        num_threads=2, provider="cpu")


def transcribe(data):
    with wave.open(io.BytesIO(data), "rb") as src:
        if src.getparams()[:3] != (1, 2, RATE):
            raise ModelError("语音格式应为 16 kHz 单声道 PCM16")
        pcm = src.readframes(src.getnframes())
    return transcribe_stream((pcm,), cancel=Event())


def transcribe_stream(frames: Iterable[bytes], *, cancel: Event,
                      on_partial: Callable[[str], None] | None = None) -> str:
    """Decode arriving 16 kHz mono PCM16 frames. Only the final result is a command."""
    if cancel.is_set():
        return ""
    model = recognizer()
    if cancel.is_set():
        return ""
    stream = model.create_stream()
    if cancel.is_set():
        return ""
    previous = ""
    for pcm in frames:
        if cancel.is_set():
            return ""
        if not isinstance(pcm, bytes) or len(pcm) % 2:
            raise ModelError("语音格式应为 16 kHz 单声道 PCM16")
        if not pcm:
            continue
        samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
        stream.accept_waveform(RATE, samples)
        while not cancel.is_set() and model.is_ready(stream):
            model.decode_stream(stream)
            if on_partial and not cancel.is_set():
                partial = model.get_result(stream).strip()
                if partial and partial != previous and not cancel.is_set():
                    previous = partial
                    on_partial(partial)
        if cancel.is_set():
            return ""
    if cancel.is_set():
        return ""
    # The Zipformer needs right context for its last chunk. Pad once, without sleeping.
    stream.accept_waveform(RATE, np.zeros(600 * RATE // 1000, dtype="float32"))
    stream.input_finished()
    while not cancel.is_set() and model.is_ready(stream):
        model.decode_stream(stream)
    if cancel.is_set():
        return ""
    text = model.get_result(stream).strip()
    if cancel.is_set():
        return ""
    if not text:
        raise ModelError("没有识别到指令，请再试一次")
    return text


@lru_cache(maxsize=1)
def synthesizer():
    model, lexicon, tokens, *rules = files(
        "tts", ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "date.fst", "number.fst"))
    vits = sherpa.OfflineTtsVitsModelConfig(model=model, lexicon=lexicon, tokens=tokens)
    cfg = sherpa.OfflineTtsModelConfig(vits=vits, num_threads=2, provider="cpu")
    return sherpa.OfflineTts(sherpa.OfflineTtsConfig(model=cfg, rule_fsts=",".join(rules)))


def release_vits():
    # The fallback can recreate the model on demand. Do not evict a model
    # while a native generation still owns it.
    with _tts_lock:
        synthesizer.cache_clear()


def release_idle(voice):
    """Called between turns. Keep KWS and the active recognizer ready for joined commands."""
    from .mili import worker
    now = monotonic()
    worker.release_idle(now)
    # A rarely used backup need not remain resident alongside the primary voice.
    if synthesizer.cache_info().currsize and _tts_lock.acquire(blocking=False):
        try:
            if now - _vits_used >= (300 if voice == "vits" else 30):
                synthesizer.cache_clear()
        finally:
            _tts_lock.release()


def _render(text, cancel, voice):
    if voice == "luchuan":
        from . import mili
        try:
            return mili.synthesize(text, cancel), voice
        except mili.Unavailable as failure:
            if cancel and cancel.is_set():
                return b"", voice
            # A failed clause must never replay previous audio. A hung worker
            # should cost at most one timeout per turn, even for a long answer.
            mili.worker.fallbacks += 1
            if failure.use_backup:
                voice = "vits"
    return _generate(text, cancel), voice


def speak(text, *, voice="vits"):
    # Bound memory for untrusted, unusually long model replies.
    return _render(text[:300], None, voice)[0]


def _generate(text: str, cancel: Event | None = None) -> bytes:
    global _vits_used
    # A cancelled turn and its replacement can briefly share one native VITS engine.
    with _tts_lock:
        if cancel and cancel.is_set():
            return b""
        engine = synthesizer()
        if cancel and cancel.is_set():
            return b""
        sound = engine.generate(text, sid=21)
        _vits_used = monotonic()
    if cancel and cancel.is_set():
        return b""
    samples = sound.samples
    if not len(samples):
        raise ModelError("本地合成没有生成音频")
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    return wav(pcm.tobytes(), sound.sample_rate)


def _phrases(text: str | Iterable[str], cancel: Event) -> Iterator[str]:
    """Flush short clauses early, keeping common unit and digit groups together."""
    pending = ""
    remaining = 300
    parts = (text,) if isinstance(text, str) else text
    for part in parts:
        if cancel.is_set():
            return
        for char in part[:remaining]:
            pending += char
            remaining -= 1
            boundary = char in "。！？!?；;\n" or (char in "，、：" and len(pending) >= 6)
            if boundary or len(pending) >= 32 or (len(pending) >= 24 and not char.isascii()):
                if any(c.isalnum() for c in pending):
                    yield pending.strip()
                    if cancel.is_set():
                        return
                pending = ""
        if not remaining:
            break
    if any(c.isalnum() for c in pending):
        yield pending.strip()


def speak_stream(text: str | Iterable[str], *, cancel: Event, voice="vits") -> Generator[bytes, None, str | None]:
    """Yield separately decodable WAVs. The local engine generates one bounded phrase at a time."""
    if cancel.is_set():
        return
    for phrase in _phrases(text, cancel):
        audio, voice = _render(phrase, cancel, voice)
        if cancel.is_set():
            return
        yield audio
    return voice
