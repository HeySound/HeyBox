"""One-shot worker helper. Run only in a dedicated process with a validated config."""
from contextlib import ExitStack
import json
from pathlib import Path
import signal
from time import monotonic, sleep

import numpy as np

from heybox import audio, harness, local, settings
from heybox.speech_text import make_speakable
from heybox.wakewords import KEYWORDS

QUESTION = "为什么天空是蓝色的"
FRAME_BYTES = audio.FRAME * 2
TAIL_FRAMES = 24
# A diagnostic gate for a repeat analysis of the same PCM, never a wake threshold.
MIN_CORRELATION = 180


class _PresetWake(audio.Wake):
    """Use the packaged keyword table directly, without a temporary keyword file."""

    def __init__(self):
        root = Path("models/kws")
        paths = {key: str(root / (key + ".onnx")) for key in ("encoder", "decoder", "joiner")}
        self.engine = audio.sherpa_onnx.KeywordSpotter(
            **paths, tokens=str(root / "tokens.txt"), keywords_file=str(KEYWORDS), num_threads=1)
        self.words = frozenset(settings.WORDS)

    def detected(self, data, word):
        self.reset()
        self.matched = None
        for offset in range(0, len(data) - FRAME_BYTES + 1, FRAME_BYTES):
            if self.feed(data[offset:offset + FRAME_BYTES]) and self.matched == word:
                return True
        return False


def _stimulus_tts():
    # Disable VITS noise only for the calibration signal. Leave the app voice alone.
    model, lexicon, tokens, *rules = local.files(
        "tts", ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "date.fst", "number.fst"))
    vits = local.sherpa.OfflineTtsVitsModelConfig(
        model=model, lexicon=lexicon, tokens=tokens, noise_scale=0.0, noise_scale_w=0.0)
    cfg = local.sherpa.OfflineTtsModelConfig(vits=vits, num_threads=2, provider="cpu")
    return local.sherpa.OfflineTts(local.sherpa.OfflineTtsConfig(model=cfg, rule_fsts=",".join(rules)))


def _render(tts, text, sid):
    sound = tts.generate(text, sid=sid)
    pcm = (np.clip(sound.samples, -1, 1) * 32767).astype("<i2").tobytes()
    raw = audio.ma.decode(audio.wav(pcm, sound.sample_rate), sample_rate=audio.RATE, nchannels=1)
    return raw.samples.tobytes()


def _exact(pcm):
    try:
        return local.transcribe(audio.wav(pcm)) == QUESTION
    except Exception:
        return False


def _sample(detector, words, flags):
    tts = _stimulus_tts()
    candidates = (("你好小飞", 37), ("小飞小飞", 5), ("你好小飞", 16), ("小飞小飞", 12),
                  ("你好小飞", 24), ("小飞小飞", 17))
    for word, sid in candidates:
        if word not in words:
            continue
        intro = bytes(25 * FRAME_BYTES) + _render(tts, word, sid)
        intro += bytes((-len(intro)) % FRAME_BYTES + 45 * FRAME_BYTES)
        if len(intro) > 155 * FRAME_BYTES or not detector.detected(intro, word):
            continue
        flags["digital_wake"] = True
        break
    else:
        return None
    start = len(intro) - 25 * FRAME_BYTES
    for voice in (2, 17, 5, 0):
        data = intro + _render(tts, QUESTION, voice) + bytes(40 * FRAME_BYTES)
        if len(data) <= 300 * FRAME_BYTES and _exact(data[start:]):
            flags["digital_question"] = True
            return word, data, start, len(intro)
    return None


def _loopback(config, data, flags):
    """Capture only the short fixed stimulus. Context-exit errors must stop the probe."""
    player = audio.Player(flags["volume"])
    recorder = audio.Recorder()
    pcm = bytearray()
    wanted = len(data) + TAIL_FRAMES * FRAME_BYTES
    with ExitStack() as stack:
        try:
            audio.open_devices(stack, config, recorder, player)
            flags["devices_opened"] = True
            recorder.flush()
            player.start_prompt(player.decode(audio.wav(data)))
            deadline = monotonic() + wanted / (audio.RATE * 2) + 0.5
            while len(pcm) < wanted and monotonic() < deadline:
                chunk = recorder.q.get(timeout=max(0.01, deadline - monotonic()))
                pcm.extend(chunk[:wanted - len(pcm)])
            flags["stimulus_played"] = player.done.is_set() and not player.error
        except Exception:
            pass
    # Never run inference or open a network connection with the microphone active.
    flags["devices_closed"] = True
    flags["capture_ms"] = len(pcm) * 500 // audio.RATE
    flags["capture_complete"] = len(pcm) == wanted
    return pcm


def _alignment(reference, capture):
    """Best nonnegative lag in samples and absolute normalized correlation per mille."""
    x = np.frombuffer(reference, dtype="<i2").astype(np.float64)
    y = np.frombuffer(capture, dtype="<i2").astype(np.float64)
    last = min(len(y) - len(x), TAIL_FRAMES * audio.FRAME)
    if not len(x) or last < 0:
        return 0, 0
    y = y[:len(x) + last]
    x -= x.mean()
    y -= y.mean()
    power = np.sum(x * x)
    if power < 1:
        return 0, 0
    # Only full overlaps count. Normalize each window separately so a quiet
    # capture cannot appear to match just because a nearby sample is loud.
    size = 1 << (len(x) + len(y) - 2).bit_length()
    cross = np.fft.irfft(np.fft.rfft(y, size) * np.fft.rfft(x, size).conj(), size)[:last + 1]
    integral = np.concatenate(([0.], np.cumsum(y * y)))
    energy = integral[len(x):] - integral[:last + 1]
    scores = np.abs(cross) / np.sqrt(power * np.maximum(1, energy))
    offset = int(np.argmax(scores))
    return offset, min(1000, round(1000 * float(scores[offset])))


def _diagnose(pcm, sample, detector, flags):
    word, data, start, stop = sample
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    flags["peak"] = int(np.max(np.abs(samples)))
    flags["rms"] = int(np.sqrt(np.mean(samples ** 2)))
    # The synthetic sample has a 500 ms silent lead-in.
    flags["floor_rms"] = int(np.sqrt(np.mean(samples[:audio.RATE // 3] ** 2)))
    if not flags["stimulus_played"]:
        return
    flags["acoustic_wake"] = detector.detected(pcm[:stop], word)
    flags["acoustic_question"] = _exact(pcm[start:])
    if not flags["capture_complete"]:
        return
    lag, score = _alignment(data, pcm)
    flags["correlation"] = score
    if score < MIN_CORRELATION:
        return
    flags["reference_found"] = True
    flags["lag_ms"] = round(1000 * lag / audio.RATE)
    if flags["acoustic_wake"] and flags["acoustic_question"]:
        return
    # Re-analyze only captured samples, never mix in reference audio. Keep
    # the raw outcomes even when the post-processed diagnostics succeed.
    aligned = samples[lag:lag + len(data) // 2]
    gain = min(4, 32767 // max(1, flags["peak"]))
    enhanced = (aligned * max(1, gain)).astype("<i2").tobytes()
    flags["rechecked"] = True
    flags["aligned_wake"] = detector.detected(enhanced[:stop], word)
    flags["aligned_question"] = _exact(enhanced[start:])


def _acoustic(config, detector, sample, flags):
    data = sample[1]
    # A native device open/close can hang even when the callback queue is bounded.
    if __name__ == "__main__":
        signal.alarm(10)
    try:
        pcm = _loopback(config, data, flags)
    finally:
        if __name__ == "__main__":
            signal.alarm(0)
    if not pcm:
        return
    try:
        _diagnose(pcm, sample, detector, flags)
    except (ValueError, RuntimeError, ArithmeticError):
        pass


def _announce(config, flags, reply):
    short = make_speakable(reply).split("。", 1)[0][:36].strip()
    if not short:
        return
    prompt = local.speak(short + "。")
    flags["answer_tts"] = True
    outputs = audio.devices()["speaker"]
    choice = config["speaker"]
    if choice and choice not in outputs:
        return
    player = audio.Player(flags["volume"])
    with audio.ma.PlaybackDevice(sample_rate=audio.OUTPUT_RATE, nchannels=2,
                                 device_id=audio.device_id(outputs.get(choice)),
                                 buffersize_msec=60, backends=audio.BACKENDS) as device:
        feed = player.playback()
        next(feed)
        player.start_prompt(player.decode(prompt))
        device.start(feed)
        if player.done.wait(18) and not player.error:
            sleep(0.24)
            flags["answer_played"] = True


def run(config):
    """Return booleans and aggregate integers only. No logs or saved audio."""
    flags = dict(config_ok=False, digital_wake=False, digital_question=False, volume=0,
                 devices_opened=False, devices_closed=False, stimulus_played=False,
                 capture_complete=False, capture_ms=0, peak=0, rms=0,
                 acoustic_wake=False, acoustic_question=False,
                 floor_rms=0, correlation=0, lag_ms=0, reference_found=False,
                 rechecked=False, aligned_wake=False, aligned_question=False,
                 chat_attempted=False, chat_ok=False, chat_ms=0, answer_tts=False,
                 answer_played=False)
    try:
        if (config["local_asr"] is not True or config["local_tts"] is not True
                or not config["mic"] or not config["speaker"]
                or config["dialog"] != "model" or type(config["volume"]) is not int
                or not 1 <= config["volume"] <= 100 or not isinstance(config["wake"], list)
                or not any(word in config["wake"] for word in settings.WORDS)):
            return flags
        keys = ("mic", "speaker", "network", "dialog", "chat_url", "chat_model", "chat_key",
                "stream_chat", "duplex")
        safe = {**settings.DEFAULTS, **{key: config[key] for key in keys}}
        flags["volume"] = safe["volume"] = min(15, config["volume"])
        flags["config_ok"] = True
        detector = _PresetWake()
        sample = _sample(detector, config["wake"], flags)
        if not sample:
            return flags
        _acoustic(safe, detector, sample, flags)
        del detector, sample
        # The sole question comes from the verified synthetic sample. No capture,
        # transcript, previous dialogue, music account or agent enters this call.
        if not (flags["devices_opened"] and flags["devices_closed"] and flags["digital_question"]):
            return flags
        models = settings.models(safe)
        speaker = harness.SpeakerHarness(safe, models, audio.Player(safe["volume"]), lambda _: None)
        start = monotonic()
        flags["chat_attempted"] = True
        try:
            if safe["duplex"] and safe["stream_chat"]:
                reply = "".join(speaker.handle(QUESTION, stream=True))
            else:
                reply = speaker.handle(QUESTION)
            flags["chat_ok"] = isinstance(reply, str) and bool(reply.strip())
        finally:
            flags["chat_ms"] = round((monotonic() - start) * 1000)
            models.reset()
        if flags["chat_ok"]:
            _announce(safe, flags, reply)
    except (NameError, AttributeError, TypeError):
        # Do not turn programming errors into misleading hardware diagnoses.
        raise
    except Exception:
        pass
    return flags


if __name__ == "__main__":
    print(json.dumps(run(settings.load())), flush=True)
