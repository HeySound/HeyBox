"""Read ALSA mixer metadata. No playback, capture, or system mixer writes."""
from pathlib import Path
import re
import shutil
import subprocess
import sys

from . import devices

ROUTE = re.compile(r"plughw:CARD=([A-Za-z0-9_-]{1,32}),DEV=(\d{1,3})")


def read_card(card):
    binary = shutil.which("amixer", path="/usr/bin:/bin:/usr/sbin:/sbin")
    if not binary or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", card):
        return ""
    try:
        result = subprocess.run([binary, "-c", card, "scontents"], timeout=1, check=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env={"LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.decode("ascii", "replace")


def levels(text, direction):
    # A joined mute switch may be on a Mono row even with separate L/R levels.
    # Mic monitoring has Playback rows too. Never use those for either direction.
    playback = direction == "speaker"
    controls = ("PCM", "Master", "Speaker", "Speakers") if playback else ("Mic", "Capture", "Microphone")
    stream = "Playback" if playback else "Capture"
    percentages, muted, decibels = [], [], []
    for section in text.split("Simple mixer control ")[1:]:
        if not any(section.startswith(f"'{control}',0\n") for control in controls):
            continue
        # A mono USB control may put "Playback ... Capture ..." on one line.
        # Ignore channel descriptions and limits, which have no direction prefix.
        rows = []
        for line in section.splitlines():
            values = line.partition(": ")[2]
            if not values.startswith(("Playback ", "Capture ")):
                continue
            match = re.search(rf"\b{stream} (.*?)(?= (?:Playback|Capture) |$)", values)
            if match:
                rows.append(match[1])
        switches = re.findall(r"\[(on|off)\]", " ".join(rows))
        if switches:
            muted.append("on" not in switches)
        active = " ".join(row for row in rows if "[off]" not in row)
        volumes = [int(v) for v in re.findall(r"\[(\d{1,3})%\]", active) if int(v) <= 100]
        if volumes:
            percentages.append(max(volumes))
        gains = [float(v) for v in re.findall(r"\[([+-]?\d{1,3}(?:\.\d{1,2})?)dB\]", active)]
        if gains:
            decibels.append(max(gains))
    return {"muted": any(muted) if muted else None, "percent": min(percentages, default=None),
            "db": min(decibels, default=None)}


def inspect(config, root=Path("/proc/asound")):
    """Return only numeric level summaries for saved, enumerated hardware."""
    if not sys.platform.startswith("linux"):
        return {"mic": None, "speaker": None, "pair": ""}
    available = devices.linux_devices(root)
    cards = {}
    result = {}
    for key in ("mic", "speaker"):
        route = ROUTE.fullmatch(available[key].get(config[key], ""))
        result[key] = None
        if route:
            card = route[1]
            if card not in cards:
                cards[card] = read_card(card)
            result[key] = levels(cards[card], key)
    pairs = []
    for name, playback in available["speaker"].items():
        route = ROUTE.fullmatch(playback)
        if (route and available["mic"].get(name) == playback
                and (root / route[1] / "usbmixer").is_file()):
            pairs.append(name)
    # Offer a choice only if there is one unambiguous USB input/output pair.
    result["pair"] = pairs[0] if len(pairs) == 1 else ""
    return result
