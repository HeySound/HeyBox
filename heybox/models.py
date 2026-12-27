"""Independent OpenAI-compatible speech and chat clients for one speaker."""

import json
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from ipaddress import ip_address
from secrets import token_hex
from threading import Lock, Timer
from time import monotonic
from urllib.parse import urlsplit

from . import network as outbound


class ModelError(RuntimeError):
    """Only safe, user-facing diagnostics. Never expose provider responses."""


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    model: str
    api_key: str = field(default="", repr=False)
    network: str = field(default="", kw_only=True)

    def __post_init__(self):
        outbound.validate(self.network)
        url = self.base_url
        try:
            if (not isinstance(url, str) or not url.isascii()
                    or any(ord(c) <= 32 or ord(c) == 127 or c in "?#\\" for c in url)):
                raise ValueError
            parts = urlsplit(url)
            host = parts.hostname
            if (not host or parts.username is not None or "%" in host
                    or parts.port == 0 or parts.netloc.endswith(":")):
                raise ValueError
            if parts.scheme == "http":
                if host != "localhost" and not ip_address(host).is_loopback:
                    raise ValueError
            elif parts.scheme != "https":
                raise ValueError
        except ValueError:
            raise ModelError("模型地址须为 HTTPS 或本机回环 HTTP，不能带用户信息、查询参数或片段") from None
        if not isinstance(self.model, str) or not self.model.strip() or not self.model.isprintable():
            raise ModelError("请检查模型名称")
        if (not isinstance(self.api_key, str) or not self.api_key.isascii()
                or not self.api_key.isprintable() or any(c.isspace() for c in self.api_key)):
            raise ModelError("请检查模型密钥格式")

    def post(self, label: str, route: str, body: bytes, content_type: str,
             limit: int = 1 << 20) -> bytes:
        return self._request(label, "POST", route, body, content_type, limit, 60)

    def list_models(self) -> bytes:
        return self._request("助手目录", "GET", "/models", None, "application/json", 1 << 20, 8)

    def _request(self, label, method, route, body, content_type, limit, timeout):
        # Direct connections neither consult proxy environment variables nor follow redirects.
        url = urlsplit(self.base_url)
        secure = url.scheme == "https"
        host = "127.0.0.1" if not secure and url.hostname == "localhost" else url.hostname
        transport = HTTPSConnection if secure else HTTPConnection
        headers = {"Content-Type": content_type}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        try:
            address = outbound.source(self.network, host)
        except OSError:
            raise ModelError("所选网卡暂无可用的 IPv4 地址") from None
        try:
            with closing(transport(host, url.port, timeout=timeout, source_address=address)) as conn:
                conn.request(method, url.path.rstrip("/") + route, body, headers)
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise ModelError(f"{label}服务返回 HTTP {response.status}")
                    data = response.read(limit + 1)
                    if len(data) > limit:
                        raise ModelError(f"{label}响应过大")
                    if response.length:
                        raise ModelError(f"{label}响应不完整")
                    return data
        except TimeoutError:
            raise ModelError(f"{label}服务超时") from None
        except (OSError, HTTPException, ValueError):
            raise ModelError(f"{label}服务连接失败") from None


def _text(data: bytes, label: str, *keys: str | int) -> str:
    try:
        value = json.loads(data)
        for key in keys:
            value = value[key]
        if isinstance(value, str) and value.strip():
            return value.strip()
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        pass
    raise ModelError(f"{label}未返回有效文本")


class Models:
    def __init__(self, asr: Endpoint, chat: Endpoint, tts: Endpoint, voice: str,
                 *, local_asr=False, local_tts=False):
        self.asr, self.chat, self.tts = asr, chat, tts
        self.local_asr, self.local_tts = local_asr, local_tts
        self.voice = voice
        self._history: deque[tuple[float, str, str]] = deque(maxlen=4)
        self._lock = Lock()
        self._timer = None

    def reset(self):
        with self._lock:
            self._history.clear()
            if self._timer:
                self._timer.cancel()
                self._timer = None

    def _expire(self):
        # A single timer drops expired dialogue even when the speaker is idle.
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            now = monotonic()
            while self._history and self._history[0][0] <= now:
                self._history.popleft()
            if self._history:
                timer = Timer(self._history[0][0] - now, self._expire)
                self._timer = timer
                timer.daemon = True
                timer.start()

    def transcribe(self, wav: bytes) -> str:
        if self.local_asr:
            from .local import transcribe
            return transcribe(wav)
        boundary = token_hex(24)
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n'
            f'{self.asr.model}\r\n--{boundary}\r\n'
            'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
            'Content-Type: audio/wav\r\n\r\n'
        )
        body = head.encode() + wav + f"\r\n--{boundary}--\r\n".encode()
        data = self.asr.post("语音识别", "/audio/transcriptions", body,
                             f"multipart/form-data; boundary={boundary}")
        return _text(data, "语音识别", "text")

    def reply(self, text: str) -> str:
        now = monotonic()
        with self._lock:
            history = [(q, a) for expiry, q, a in self._history if expiry > now]
        messages = [{"role": "system", "content":
                     "你是智能音箱 HeyBox，小名小飞。请用简短自然的中文回答，控制在一百字以内，避免表格和 Markdown。"}]
        for question, answer in history:
            messages.extend([{"role": "user", "content": question},
                             {"role": "assistant", "content": answer}])
        messages.append({"role": "user", "content": text})
        body = json.dumps({"model": self.chat.model, "messages": messages}).encode()
        data = self.chat.post("对话", "/chat/completions", body, "application/json")
        answer = _text(data, "对话", "choices", 0, "message", "content")
        with self._lock:
            start_timer = not self._history
            self._history.append((now + 300, text, answer))
        if start_timer:
            self._expire()
        return answer

    def speak(self, text: str) -> bytes:
        if self.local_tts:
            from .local import speak
            return speak(text)
        body = json.dumps({"model": self.tts.model, "input": text, "voice": self.voice,
                           "response_format": "wav"}).encode()
        data = self.tts.post("语音合成", "/audio/speech", body, "application/json", 16 << 20)
        # Streaming WAVs may use placeholder chunk lengths. Leave decoding to the player.
        if len(data) <= 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            raise ModelError("语音合成未返回有效的 WAV 音频")
        return data
