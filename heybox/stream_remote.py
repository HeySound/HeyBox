"""Cancellable OpenAI-compatible HTTP streams. No credentials or response bodies in errors."""
from contextlib import suppress
import io
import json
import queue
import re
import socket
import threading
from time import monotonic
import wave

from .models import ModelError
from .speech_text import without_reasoning

_TIMEOUT = 60
_POLL = 0.04
_JSON_LIMIT = 1 << 20
_AUDIO_LIMIT = 16 << 20
_EVENT_LIMIT = 65536
# Bound abandoned DNS/TCP/TLS handshakes, which cannot be interrupted portably.
_SLOTS = threading.BoundedSemaphore(6)


class _Watch:
    def __init__(self, cancel, accept):
        self.cancel = cancel
        self.accept = accept
        self.closed = threading.Event()
        self.deadline = monotonic() + _TIMEOUT

    def stopped(self):
        return self.cancel.is_set() or self.closed.is_set() or monotonic() >= self.deadline

    def connect(self, connection):
        if self.stopped():
            raise TimeoutError
        connection.connect()
        if self.stopped():
            raise TimeoutError
        # HTTPConnection drops its socket on Connection: close. A duplicate lets
        # cancellation interrupt the response even while the caller plays audio.
        sock = connection.sock
        duplicate = socket.fromfd(sock.fileno(), sock.family, sock.type, sock.proto)

        def interrupt():
            with duplicate:
                while not self.stopped():
                    self.closed.wait(_POLL)
                with suppress(OSError):
                    duplicate.shutdown(socket.SHUT_RDWR)

        try:
            threading.Thread(target=interrupt, name="heybox-http-close", daemon=True).start()
        except RuntimeError:
            duplicate.close()
            raise
        if self.stopped():
            raise TimeoutError


def post(endpoint, label, route, body, cancel, *, mode, mime="application/json"):
    """Keep backpressure bounded and never block the audio turn on DNS or socket reads."""
    if cancel.is_set():
        return
    accept = {"chat": "text/event-stream", "transcript": "text/event-stream",
              "pcm": "audio/pcm, application/octet-stream", "wav": "audio/wav",
              "json": "application/json"}[mode]
    watch = _Watch(cancel, accept)
    items = queue.Queue(maxsize=32)

    def push(item):
        while not watch.stopped():
            try:
                items.put(item, timeout=_POLL)
                return True
            except queue.Full:
                continue
        return False

    def receive():
        try:
            with endpoint.response(label, "POST", route, body, mime, _TIMEOUT, watch=watch) as response:
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ModelError(f"{label}服务返回了不支持的编码")
                if mode == "chat":
                    chunks = _chat(_events(response))
                elif mode == "transcript":
                    chunks = _events(response, speech=True)
                elif mode == "pcm":
                    chunks = _audio(response)
                else:
                    data = endpoint.read(label, response, _AUDIO_LIMIT if mode == "wav" else _JSON_LIMIT)
                    if mode == "wav" and (len(data) <= 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE"):
                        raise ModelError("语音合成未返回有效的 WAV 音频")
                    chunks = (data,)
                for chunk in chunks:
                    if not push(chunk):
                        return
            push(None)
        except ModelError as error:
            push(ModelError(str(error)))
        except Exception:
            push(ModelError(f"{label}流式响应无效"))
        finally:
            watch.closed.set()
            _SLOTS.release()

    if not _SLOTS.acquire(blocking=False):
        raise ModelError("模型请求繁忙，请稍后重试")
    try:
        threading.Thread(target=receive, name="heybox-http", daemon=True).start()
    except RuntimeError:
        _SLOTS.release()
        raise ModelError("无法启动模型请求") from None
    try:
        while not cancel.is_set():
            if monotonic() >= watch.deadline:
                raise ModelError(f"{label}服务超时")
            try:
                item = items.get(timeout=_POLL)
            except queue.Empty:
                continue
            if cancel.is_set() or item is None:
                return
            if isinstance(item, ModelError):
                raise item
            yield item
    finally:
        watch.closed.set()


def _blocks(response, limit):
    if response.length is not None and response.length > limit:
        raise ModelError("流式响应过大")
    while block := response.read1(8192):
        limit -= len(block)
        if limit < 0:
            raise ModelError("流式响应过大")
        yield block
    if response.length:
        raise ModelError("流式响应不完整")


def _events(response, *, speech=False):
    """Split SSE at blank lines, independent of HTTP and UTF-8 chunk boundaries."""
    if response.headers.get_content_type() != "text/event-stream":
        raise ModelError("服务未返回 SSE 事件流，请检查流式选项")
    buffer = bytearray()
    fields = []
    size = 0
    for block in _blocks(response, _JSON_LIMIT):
        buffer.extend(block)
        lines = buffer.split(b"\n")
        buffer = lines.pop()
        if len(buffer) > _EVENT_LIMIT:
            raise ModelError("单条流式消息过大")
        for raw in lines:
            line = raw.removesuffix(b"\r")
            size += len(raw) + 1
            if size > _EVENT_LIMIT:
                raise ModelError("单条流式消息过大")
            if line:
                field, _, value = line.partition(b":")
                if field == b"data":
                    fields.append(value.removeprefix(b" "))
                elif field == b"event" and value.strip() == b"error":
                    raise ModelError("服务中断了流式响应")
                continue
            size = 0
            if not fields:
                continue
            payload = b"\n".join(fields).strip()
            fields.clear()
            if payload == b"[DONE]":
                return
            event = json.loads(payload.decode("utf-8"))
            if not isinstance(event, dict) or "error" in event:
                raise ModelError("流式服务返回异常")
            yield event
            if speech and event.get("type") == "transcript.text.done":
                return
    raise ModelError("流式响应缺少结束标记")


def _complete(raw):
    # An unfinished private tag can span events. Ordinary comparisons such
    # as 1 < 2 still belong to the answer, even when no '>' ever follows.
    opened = raw.rfind("<")
    if opened > raw.rfind(">"):
        tail = raw[opened + 1:].lstrip().removeprefix("/").lstrip().lower()
        for tag in ("think", "thinking", "analysis", "reasoning"):
            if tag.startswith(tail) or tail.startswith(tag):
                return raw[:opened]
    return raw


def _chat(events):
    # Keep a small bounded prefix so split and nested reasoning tags cannot
    # leak to speech. Wait for the first sentence or a closed reasoning block
    # before committing a bare prefix (some models start with an orphan tail).
    raw = complete = sent = ""
    finished = False
    for event in events:
        choices = event.get("choices")
        if not isinstance(choices, list):
            raise ModelError("对话流式响应格式不正确")
        if not choices and "usage" in event:
            continue
        if not choices or not isinstance(choices[0], dict):
            raise ModelError("对话流式响应缺少文本")
        choice = choices[0]
        if finished or choice.get("index", 0) != 0 or choice.get("finish_reason") not in (None, "stop"):
            raise ModelError("对话服务未正常结束")
        finished = choice.get("finish_reason") == "stop"
        delta = choice.get("delta")
        if (not isinstance(delta, dict) or delta.get("role") not in (None, "", "assistant")
                or delta.get("tool_calls") or delta.get("function_call")):
            raise ModelError("对话服务返回非文本内容")
        # Never consume reasoning, reasoning_content or other auxiliary fields.
        part = delta.get("content")
        if part is None or part == "":
            continue
        if not isinstance(part, str) or len(raw) + len(part) > 8192:
            raise ModelError("对话增量文本无效或过长")
        raw += part
        complete = _complete(raw)
        visible = without_reasoning(complete).lstrip()
        if not sent and not re.search(r"[。！？!?；;]|[.]\s", visible) and "</" not in complete:
            continue
        if not visible.startswith(sent):
            raise ModelError("对话服务返回了异常的思考标记")
        if len(visible) > len(sent):
            yield visible[len(sent):]
            sent = visible
    visible = without_reasoning(complete).strip()
    if not visible or not visible.startswith(sent.rstrip()):
        raise ModelError("对话未返回有效文本")
    if len(visible) > len(sent):
        yield visible[len(sent):]


def _wav(pcm, rate):
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(pcm)
    return data.getvalue()


def recording(frames, cancel):
    samples = bytearray()
    for frame in frames:
        if cancel.is_set():
            return b""
        if len(frame) % 2 or len(samples) + len(frame) > 16000 * 2 * 30:
            raise ModelError("语音识别录音格式无效或过长")
        samples.extend(frame)
    return _wav(samples, 16000) if samples and not cancel.is_set() else b""


def transcript(events, cancel, on_partial):
    partial = ""
    for event in events:
        if cancel.is_set():
            return ""
        if event.get("type") == "transcript.text.done":
            text = event.get("text")
            if isinstance(text, str) and len(text) <= 8192 and text.strip():
                return text.strip()
            break
        if event.get("type") != "transcript.text.delta":
            continue
        delta = event.get("delta")
        if not isinstance(delta, str) or len(partial) + len(delta) > 8192:
            raise ModelError("语音识别增量文本无效")
        if delta:
            partial += delta
            if on_partial is not None:
                on_partial(partial)
    if cancel.is_set():
        return ""
    raise ModelError("语音识别未返回完整的转写")


def _audio(response):
    if response.headers.get_content_type() not in ("audio/pcm", "audio/x-pcm", "audio/raw",
                                                   "application/octet-stream"):
        raise ModelError("语音合成未返回 PCM 音频，请检查流式选项")
    if (response.headers.get_param("rate", "24000") != "24000"
            or response.headers.get_param("channels", "1") != "1"):
        raise ModelError("流式语音需要 24 kHz 单声道 PCM")
    if response.length is not None and response.length % 2:
        raise ModelError("语音合成返回的 PCM 音频不完整")
    size = 9600  # 200 ms of 24 kHz mono S16LE.
    pcm = bytearray()
    first = True
    for block in _blocks(response, _AUDIO_LIMIT):
        pcm.extend(block)
        if first and len(pcm) >= 4:
            if pcm.startswith((b"RIFF", b"fLaC", b"OggS", b"ID3", b"<htm", b'{"')):
                raise ModelError("语音合成未返回裸 PCM 音频")
            first = False
        while len(pcm) >= size:
            yield _wav(pcm[:size], 24000)
            del pcm[:size]
    if first or len(pcm) % 2:
        raise ModelError("语音合成返回的 PCM 音频不完整")
    if pcm:
        yield _wav(pcm, 24000)
