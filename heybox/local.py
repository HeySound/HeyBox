"""Chinese CPU inference. Load each model once, inside the audio worker."""
from functools import lru_cache
import io
from pathlib import Path
import wave

import numpy as np
import sherpa_onnx as sherpa

from .audio import RATE, wav
from .models import ModelError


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
    model = recognizer()
    stream = model.create_stream()
    stream.accept_waveform(RATE, np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768)
    stream.accept_waveform(RATE, np.zeros(9600, dtype="float32"))
    stream.input_finished()
    while model.is_ready(stream):
        model.decode_stream(stream)
    text = model.get_result(stream).strip()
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


def speak(text):
    # Bound memory for untrusted, unusually long model replies.
    sound = synthesizer().generate(text[:300], sid=21)
    if not len(sound.samples):
        raise ModelError("本地合成没有生成音频")
    pcm = (np.clip(sound.samples, -1, 1) * 32767).astype("<i2")
    return wav(pcm.tobytes(), sound.sample_rate)
