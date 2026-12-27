"""List fnOS hardware from ALSA metadata without opening a single PCM."""
from collections import defaultdict
from pathlib import Path
import re
import sys


def linux_devices(root=Path("/proc/asound")):
    # Use the ALSA card id, not its boot-dependent number. Only kernel metadata
    # may produce an ALSA address. Never treat a saved display name as a PCM.
    cards = {}
    for line in (root / "cards").read_text(errors="replace").splitlines():
        m = re.fullmatch(r"\s*(\d{1,3})\s+\[([A-Za-z0-9_-]{1,32})\s*\]:\s*(.+?)\s+-\s+(.+)", line)
        if not m:
            continue
        number, card, driver, name = m.groups()
        if driver in ("PC-Speaker", "Dummy", "Loopback"):
            continue
        cards[int(number)] = (card, " ".join(name.split()))

    found = {"mic": {}, "speaker": {}}
    for line in (root / "pcm").read_text(errors="replace").splitlines():
        m = re.fullmatch(r"(\d{1,3})-(\d{1,3}):\s*([^:]+):(.+)", line)
        if not m or int(m[1]) not in cards:
            continue
        card, name = cards[int(m[1])]
        device = int(m[2])
        label = f"{name} · {' '.join(m[3].split())} [{card}:{device}]"
        for stream, count in re.findall(r":\s*(playback|capture)\s+(\d+)\s*(?=:|$)", ":" + m[4]):
            if int(count):
                key = "mic" if stream == "capture" else "speaker"
                found[key][label] = f"plughw:CARD={card},DEV={device}"
    return found


def device_id(value):
    if not isinstance(value, str):
        return value  # Default device or a native miniaudio ID.
    import miniaudio as ma

    # miniaudio 1.73 exposes ma_device_id as an opaque C union. Its ALSA
    # member is char alsa[256]. The driver accepts a full PCM name verbatim.
    if not re.fullmatch(r"plughw:CARD=[A-Za-z0-9_-]{1,32},DEV=\d{1,3}", value):
        raise ValueError("无效的声卡标识")
    data = value.encode("ascii") + b"\0"
    identity = ma.ffi.new("ma_device_id *")
    ma.ffi.buffer(identity)[:len(data)] = data
    return identity


def devices():
    if sys.platform.startswith("linux"):
        return linux_devices()

    import miniaudio as ma
    info = ma.Devices()

    def named(items):
        names = defaultdict(int)
        result = {}
        for item in items:
            name = item["name"]
            names[name] += 1
            suffix = "" if names[name] == 1 else f" ({names[name]})"
            result[name + suffix] = item["id"]
        return result

    return {"mic": named(info.get_captures()), "speaker": named(info.get_playbacks())}
