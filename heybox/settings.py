"""Keep credentials in the package's private configuration directory."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import network, weather
from .agent import OpenClaw
from .builtin_music import BuiltinMusic
from .models import Endpoint, Models
from .music import Music
from .wakewords import LEGACY, PRESETS, compile_words

WORDS = list(PRESETS)
DEFAULTS = {
    "weather_city": "",
    "mic": "", "speaker": "", "network": "", "wake": WORDS.copy(), "volume": 35, "autorun": False,
    "local_asr": True, "local_tts": True, "local_voice": "vits",
    "duplex": True, "aec": True, "wake_boost": False,
    "stream_asr": False, "stream_chat": False, "stream_tts": False,
    "asr_url": "http://127.0.0.1:8000/v1", "asr_model": "Qwen/Qwen3-ASR-1.7B", "asr_key": "",
    "chat_url": "http://127.0.0.1:11434/v1", "chat_model": "qwen3:4b", "chat_key": "",
    "dialog": "off", "agent_url": "http://127.0.0.1:18789/v1",
    "agent_model": "openclaw/heybox", "agent_key": "",
    "tts_url": "http://127.0.0.1:8091/v1", "tts_model": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
    "tts_key": "", "voice": "vivian",
    "music_mode": "builtin",
    "music_url": "http://127.0.0.1:14040", "music_username": "", "music_password": "",
}
SECRETS = {"asr_key", "chat_key", "tts_key", "music_password", "agent_key"}


def agent(config):
    target = Endpoint(config["agent_url"], config["agent_model"], config["agent_key"],
                      network=config["network"])
    return OpenClaw(target) if config["dialog"] == "openclaw" else None


def models(config):
    online = config["asr_url"].lower().startswith(("ws://", "wss://"))
    if online and not (config["duplex"] or config["local_asr"]):
        raise ValueError("实时识别需要开启全双工语音对话，或改用 HTTP 识别服务")

    def endpoint(key):
        url = config[key + "_url"]
        if key == "asr" and online:
            # Use the same validation, DNS and network selection as HTTP endpoints.
            url = "http" + url[2:]
        name = "sherpa-onnx" if key == "asr" and online else config[key + "_model"]
        return Endpoint(url, name, config[key + "_key"],
                        network=config["network"])
    return Models(endpoint("asr"), endpoint("chat"), endpoint("tts"), config["voice"],
                  local_asr=config["local_asr"], local_tts=config["local_tts"],
                  local_voice=config.get("local_voice", "vits"),
                  online_asr=online, stream_asr=config["stream_asr"], stream_chat=config["stream_chat"],
                  stream_tts=config["stream_tts"])


def music(config):
    if config["music_mode"] == "builtin":
        return BuiltinMusic()
    return external_music(config)


def external_music(config):
    return Music(config["music_url"], config["music_username"], config["music_password"],
                 network=config["network"])


def public(config):
    from . import mili
    return {
        "mili_available": mili.worker.available(),
        "settings": {k: v for k, v in config.items() if k not in SECRETS},
        "saved": [k for k in SECRETS if config[k]], "words": WORDS, "cities": list(weather.CITIES),
    }


def merge(old, changes):
    if not isinstance(changes, dict) or not changes.keys() <= DEFAULTS.keys():
        raise ValueError("配置字段不正确")
    for key, value in changes.items():
        if type(value) is not type(DEFAULTS[key]):
            raise ValueError("配置类型不正确")
        if isinstance(value, str) and (len(value) > 2048 or not value.isprintable()):
            raise ValueError("请检查配置长度及特殊字符")
    cfg = {**old, **changes}
    # A saved 1.0 library or an older panel submitting its login always meant OpenSubsonic.
    if "music_mode" not in changes and changes.get("music_username"):
        cfg["music_mode"] = "external"
    if cfg["music_mode"] not in ("builtin", "external"):
        raise ValueError("请选择音乐接入方式")
    if cfg["weather_city"]:
        city = cfg["weather_city"].strip().removesuffix("市")
        if city not in weather.CITIES:
            raise ValueError("请选择列表里的天气城市")
        cfg["weather_city"] = city
    for key in SECRETS:
        url = key.split("_")[0] + "_url"
        if key not in changes and (old[url] != cfg[url] or (
                key == "music_password" and old["music_username"] != cfg["music_username"]) or (
                key == "agent_key" and old["agent_model"] != cfg["agent_model"])):
            cfg[key] = ""  # Never carry an old secret to a new service.
    compile_words(cfg["wake"])
    network.validate(cfg["network"])
    if not 1 <= cfg["volume"] <= 100 or not cfg["voice"].strip():
        raise ValueError("请检查音量及合成音色")
    if cfg["local_voice"] not in ("vits", "luchuan"):
        raise ValueError("请选择内置合成音色")
    if cfg["dialog"] not in ("model", "openclaw", "off"):
        raise ValueError("请选择对话方式")
    agent(cfg)
    models(cfg)
    if cfg["music_password"] or cfg["music_username"]:
        external_music(cfg)
    else:
        Music(cfg["music_url"], "validate", "validate")
    return cfg


def path():
    return Path(os.environ["TRIM_PKGETC"]) / "settings.json"


def pending_path():
    return path().with_name(".pending.json")


def load(*, candidate=False):
    try:
        saved = json.loads((pending_path() if candidate else path()).read_bytes())
    except FileNotFoundError:
        if candidate:
            raise
        return {**DEFAULTS, "wake": WORDS.copy()}
    # Only migrate legacy settings on read. An explicit list can opt back into an old phrase.
    if isinstance(saved, dict) and saved.get("wake") in LEGACY:
        saved["wake"] = WORDS.copy()
    return merge(DEFAULTS, saved)


def save(config, *, candidate=False):
    dest = pending_path() if candidate else path()
    with NamedTemporaryFile(dir=dest.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        try:
            # A cleared weather setting should still be readable by the 0.5.1 package.
            stored = dict(config)
            # Retain compatibility with 1.0 whenever the choice can be inferred.
            if stored.get("music_mode") == ("external" if stored.get("music_username") else "builtin"):
                stored.pop("music_mode", None)
            if stored.get("local_voice") == "vits":
                stored.pop("local_voice", None)
            # Default v1 choices need no new keys in 0.6 settings.
            for key in ("duplex", "aec", "stream_asr", "stream_chat", "stream_tts", "wake_boost"):
                if stored.get(key) == DEFAULTS[key]:
                    stored.pop(key, None)
            if not stored.get("weather_city"):
                stored.pop("weather_city", None)
            json.dump(stored, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, dest)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
