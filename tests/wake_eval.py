"""Offline sensitivity comparison, using bundled CPU models and synthetic speech.

Run python -B -m tests.wake_eval. This is a development comparison on fixed
examples, not a human accuracy estimate or a room/echo simulation. Uses no
real device, remote services, recordings, or files of synthesized speech.
"""
from collections import Counter

import numpy as np

from heybox import audio, echo, probe, settings

OTHER = """
你好小爱 小爱小爱 你好小盒 你好小美 小飞 小飞机 你好小风 小飞小鱼 你好小明 小飞快来
请关掉音乐 帮我查一下今天的天气 再见小飞 你好吗 小飞是谁 放首歌给我听 小非去哪了 我喜欢小飞 小飞在吗 你好小新
今天天气怎么样 小飞侠 打开飞牛音乐 你好小天 小美小美 你好飞牛 小飞你好 小飞小美 你好小黑 小菲同学
""".split()
VOICES = (1, 5, 9, 11, 18, 21, 25, 27, 37, 42, 48, 55, 64, 70, 74, 83, 106, 123, 139, 165)


def scale(signal, peak, noise, rng):
    samples = signal * peak / max(1, np.abs(signal).max()) + noise * rng.normal(size=signal.size)
    return np.rint(samples).clip(-32768, 32767).astype("<i2").tobytes()


def examples():
    model = probe._stimulus_tts()
    pos, neg = np.random.default_rng(201), np.random.default_rng(429)
    for sid in range(3, 168, 8):
        for word in settings.WORDS:
            sample = np.frombuffer(probe._render(model, word, sid), "<i2").astype(float)
            sample = np.pad(sample, (8000 + sid * 11, 14800))
            for name, peak, noise in (("clean", 12500, 0), ("weak", 450, 7), ("noisy", 3200, 70)):
                pcm = scale(sample, peak, noise, pos)
                yield name, word, pcm, pcm
    for sid in VOICES:
        for word in OTHER:
            pcm = bytes(12000) + probe._render(model, word, sid) + bytes(29200)
            peak, noise = (450, 7) if sid % 2 else (3200, 70)
            yield "other", None, pcm, scale(np.frombuffer(pcm, "<i2").astype(float), peak, noise, neg)


def run(detectors, pcm, use_aec):
    processor = echo.EchoCanceller() if use_aec else None
    stride = audio.FRAME * 2
    found = {}
    for detector in detectors.values():
        detector.reset()
    try:
        for offset in range(0, len(pcm), stride):
            frame = pcm[offset:offset+stride].ljust(stride, b"\0")
            if processor:
                processor.render(bytes(3840))
                frame = processor.process(frame)
                assert processor.active, "WebRTC not available"
            for mode, detector in detectors.items():
                if mode not in found and detector.feed(frame):
                    found[mode] = detector.matched
    finally:
        if processor:
            processor.close()
    return found


def main():
    detectors = {name: audio.Wake(settings.WORDS, boost=boost)
                 for name, boost in (("standard", False), ("boost", True))}
    scores = Counter()
    total = Counter()
    for name, expected, raw, noisy in examples():
        total[name] += 1
        for path, signal in (("raw", raw), ("aec-noisy-negatives", noisy)):
            for mode, match in run(detectors, signal, path != "raw").items():
                if expected is None or expected == match:
                    scores[path, mode, name] += 1
    print("Matched wake phrases and false accepts by test group", dict(total))
    for path in ("raw", "aec-noisy-negatives"):
        for mode in detectors:
            print(path, mode, {name: scores[path, mode, name] for name in total})


if __name__ == "__main__":
    main()
