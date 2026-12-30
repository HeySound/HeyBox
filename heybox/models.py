"""Independent OpenAI-compatible speech and chat clients for one speaker."""

import json
from collections import deque
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from secrets import token_hex
from threading import Event, Lock, Timer
from time import monotonic
from urllib.parse import urlsplit
from weakref import WeakSet

from . import network as outbound
from .speech_text import without_reasoning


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
        try:
            outbound.service_url(self.base_url)
        except ValueError:
            raise ModelError("模型或网关地址无效。HTTP 仅限本机或局域网，公网须用 HTTPS。请勿附带账号、参数或片段") from None
        if not isinstance(self.model, str) or not self.model.strip() or not self.model.isprintable():
            raise ModelError("请检查模型名称")
        if (not isinstance(self.api_key, str) or not self.api_key.isascii()
                or not self.api_key.isprintable() or any(c.isspace() for c in self.api_key)):
            raise ModelError("请检查模型密钥格式")

    def post(self, label: str, route: str, body: bytes, content_type: str,
             limit: int = 1 << 20) -> bytes:
        return self._request(label, "POST", route, body, content_type, limit, 60)

    def list_models(self, label="助手目录") -> bytes:
        return self._request(label, "GET", "/models", None, "application/json", 1 << 20, 8)

    @contextmanager
    def response(self, label, method, route, body, content_type, timeout, *, watch=None):
        # Direct connections neither consult proxy environment variables nor follow redirects.
        url = urlsplit(self.base_url)
        transport = HTTPSConnection if url.scheme == "https" else HTTPConnection
        try:
            target = outbound.target(url, self.network)
        except outbound.TargetError as error:
            raise ModelError(str(error)) from None
        headers = {**target.headers, "Content-Type": content_type}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        try:
            with closing(transport(target.host, target.port, timeout=timeout,
                                   source_address=target.source)) as conn:
                if watch is not None:
                    watch.connect(conn)
                    headers["Accept"] = watch.accept
                conn.request(method, url.path.rstrip("/") + route, body, headers)
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise ModelError(f"{label}服务返回 HTTP {response.status}")
                    yield response
        except TimeoutError:
            raise ModelError(f"{label}服务超时") from None
        except (OSError, HTTPException, ValueError):
            raise ModelError(f"{label}服务连接失败") from None

    def _request(self, label, method, route, body, content_type, limit, timeout):
        with self.response(label, method, route, body, content_type, timeout) as response:
            return self.read(label, response, limit)

    @staticmethod
    def read(label, response, limit):
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ModelError(f"{label}响应过大")
        if response.length:
            raise ModelError(f"{label}响应不完整")
        return data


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
                 *, local_asr=False, local_tts=False, local_voice="vits",
                 stream_asr=False, stream_chat=False, stream_tts=False, online_asr=False):
        self.asr, self.chat, self.tts = asr, chat, tts
        self.local_asr, self.local_tts = local_asr, local_tts
        self.online_asr = online_asr
        self.local_voice = local_voice
        self._tts_backups: WeakSet[Event] = WeakSet()
        self.stream_asr, self.stream_chat, self.stream_tts = stream_asr, stream_chat, stream_tts
        self.voice = voice
        self._history: deque[tuple[float, str, str, Event | None]] = deque(maxlen=4)
        self._generation = 0
        self._lock = Lock()
        self._timer = None

    def reset(self):
        with self._lock:
            self._generation += 1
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

    def prepare_asr(self):
        """Load the local recognizer before announcing readiness. No network I/O."""
        if self.local_asr:
            from .local import recognizer
            recognizer()

    def transcribe(self, wav: bytes) -> str:
        if self.local_asr:
            from .local import transcribe
            return transcribe(wav)
        if self.online_asr:
            raise ModelError("实时语音识别需要开启全双工语音对话")
        body, mime = self._recording(wav)
        data = self.asr.post("语音识别", "/audio/transcriptions", body, mime)
        return _text(data, "语音识别", "text")

    def _recording(self, wav, *, stream=False):
        boundary = token_hex(24)
        option = f'Content-Disposition: form-data; name="stream"\r\n\r\ntrue\r\n--{boundary}\r\n' if stream else ""
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n'
            f'{self.asr.model}\r\n--{boundary}\r\n{option}'
            'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
            'Content-Type: audio/wav\r\n\r\n'
        )
        body = head.encode() + wav + f"\r\n--{boundary}--\r\n".encode()
        return body, f"multipart/form-data; boundary={boundary}"

    def transcribe_stream(self, frames, *, cancel, on_partial=None):
        if cancel.is_set():
            return ""
        if self.local_asr:
            from .local import transcribe_stream
            return transcribe_stream(frames, cancel=cancel, on_partial=on_partial)
        if self.online_asr:
            from .online_asr import transcribe
            return transcribe(self.asr, frames, cancel=cancel, on_partial=on_partial)
        from . import stream_remote as remote
        wav = remote.recording(frames, cancel)
        if not wav or cancel.is_set():
            return ""
        body, mime = self._recording(wav, stream=self.stream_asr)
        items = remote.post(self.asr, "语音识别", "/audio/transcriptions", body, cancel, mime=mime,
                            mode="transcript" if self.stream_asr else "json")
        with closing(items):
            if self.stream_asr:
                return remote.transcript(items, cancel, on_partial)
            data = next(items, None)
            return "" if cancel.is_set() else _text(data, "语音识别", "text")

    def _question(self, text, stream=False):
        with self._lock:
            self._generation += 1
            generation = self._generation
            now = monotonic()
            # A user can interrupt after the model finished but before TTS finishes.
            history = [(q, a) for expiry, q, a, token in self._history
                       if expiry > now and (token is None or not token.is_set())]
        messages = [{"role": "system", "content":
                     "你是智能音箱 HeyBox，小名小飞。请用简短自然的中文回答，控制在一百字以内，避免表格和 Markdown。"}]
        for question, answer in history:
            messages.extend([{"role": "user", "content": question},
                             {"role": "assistant", "content": answer}])
        messages.append({"role": "user", "content": text})
        request = {"model": self.chat.model, "messages": messages}
        if stream:
            request["stream"] = True
        return generation, json.dumps(request).encode()

    def _remember(self, generation, text, answer, cancel=None):
        with self._lock:
            if self._generation != generation or (cancel is not None and cancel.is_set()):
                return
            start_timer = not self._history
            self._history.append((monotonic() + 300, text, answer, cancel))
        if start_timer:
            self._expire()

    def reply(self, text: str) -> str:
        generation, body = self._question(text)
        data = self.chat.post("对话", "/chat/completions", body, "application/json")
        # Some servers put reasoning blocks in content. Don't replay those on follow-ups.
        answer = without_reasoning(_text(data, "对话", "choices", 0, "message", "content")).strip()
        if not answer:
            raise ModelError("对话未返回有效文本")
        self._remember(generation, text, answer)
        return answer

    def reply_stream(self, text, *, cancel):
        if cancel.is_set():
            return
        from . import stream_remote as remote
        generation, body = self._question(text, self.stream_chat)
        items = remote.post(self.chat, "对话", "/chat/completions", body, cancel,
                            mode="chat" if self.stream_chat else "json")
        chunks = []
        with closing(items):
            for chunk in items:
                if cancel.is_set():
                    return
                if not self.stream_chat:
                    chunk = without_reasoning(_text(chunk, "对话", "choices", 0, "message", "content")).strip()
                if chunk:
                    chunks.append(chunk)
                    yield chunk
        if cancel.is_set():
            return
        answer = "".join(chunks).strip()
        if not answer:
            raise ModelError("对话未返回有效文本")
        self._remember(generation, text, answer, cancel)

    def _speech(self, text, fmt):
        return json.dumps({"model": self.tts.model, "input": text, "voice": self.voice,
                           "response_format": fmt}).encode()

    def speak_stream(self, text, *, cancel):
        if cancel.is_set():
            return
        if self.local_tts:
            from .local import speak_stream
            # Separate streamed sentences in the same answer share one cancellation
            # token. Avoid repeatedly waiting for a hung child in later sentences.
            with self._lock:
                voice = "vits" if cancel in self._tts_backups else self.local_voice
            final_voice = yield from speak_stream(text, cancel=cancel, voice=voice)
            if voice == "luchuan" and final_voice == "vits":
                with self._lock:
                    self._tts_backups.add(cancel)
            return
        from . import stream_remote as remote
        mode = "pcm" if self.stream_tts else "wav"
        yield from remote.post(self.tts, "语音合成", "/audio/speech", self._speech(text, mode),
                               cancel, mode=mode)

    def speak(self, text: str) -> bytes:
        if self.local_tts:
            from .local import speak
            return speak(text, voice=self.local_voice)
        body = self._speech(text, "wav")
        data = self.tts.post("语音合成", "/audio/speech", body, "application/json", 16 << 20)
        # Streaming WAVs may use placeholder chunk lengths. Leave decoding to the player.
        if len(data) <= 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            raise ModelError("语音合成未返回有效的 WAV 音频")
        return data
