"""One sherpa-onnx online WebSocket per utterance. No fallback or reconnect."""
from contextlib import suppress
import json
import logging
import socket
import threading
from time import monotonic

import numpy as np
from websockets.exceptions import ConnectionClosedOK
from websockets.sync.client import connect

from . import network
from .models import ModelError

_OPEN = 8
_TIMEOUT = 45
_POLL = 0.04
_MAX_PCM = 15 * 16000 * 2
# Bound pending DNS and TCP connects, which cannot be stopped portably.
_SLOTS = threading.BoundedSemaphore(4)
_LOG = logging.Logger("heybox.online_asr")
_LOG.disabled = True  # WebSocket debug traces can include headers and audio.
_INVALID = "实时识别服务未返回有效的完整转写"


class _Upload:
    """Send on a separate thread so partial results arrive even between input frames."""

    def __init__(self, cancel):
        self.cancel = cancel
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.eof = threading.Event()
        self.control = self.ws = self.error = None

    def stopped(self):
        return self.stop.is_set() or self.cancel.is_set()

    def _send(self, ws, frames):
        self.ws = ws
        self.ready.set()
        total = 0
        for pcm in frames:
            if self.stopped():
                return
            if not isinstance(pcm, bytes) or len(pcm) % 2 or total + len(pcm) > _MAX_PCM:
                self.error = "实时识别仅支持最多十五秒的 16 kHz 单声道 PCM16 音频"
                return
            if pcm:
                total += len(pcm)
                samples = np.frombuffer(pcm, dtype="<i2").astype("<f4")
                samples /= 32768
                ws.send(samples.tobytes())
        if self.stopped():
            return
        if not total:
            self.error = "没有听到语音，请重试"
            return
        self.eof.set()
        ws.send("Done")
        self.stop.wait(_TIMEOUT + _OPEN)

    def run(self, endpoint, frames):
        try:
            url = network.service_url(endpoint.base_url)
            target = network.target(url, endpoint.network)
            if self.stopped():
                return
            uri = url._replace(scheme="wss" if url.scheme == "https" else "ws").geturl()
            headers = {"Authorization": "Bearer " + endpoint.api_key} if endpoint.api_key else {}
            with socket.create_connection((target.host, target.port), timeout=_OPEN,
                                          source_address=target.source) as sock:
                sock.settimeout(None)
                # Keep a duplicate for interrupting even the TLS handshake or a blocked send.
                with sock.dup() as control:
                    self.control = control
                    if self.stopped():
                        return
                    # The URI preserves Host and TLS verification. The connected socket
                    # pins the destination. The sync 16.0 client rejects redirects.
                    with connect(uri, sock=sock, additional_headers=headers, proxy=None,
                                 open_timeout=_OPEN, close_timeout=0.25, compression=None,
                                 max_size=65536, max_queue=8, logger=_LOG) as ws:
                        if self.stopped():
                            return
                        self._send(ws, frames)
        except network.TargetError as error:
            self.error = str(error)
        except TimeoutError:
            self.error = "实时识别服务超时"
        except Exception:
            self.error = "实时识别服务连接失败，请检查地址、证书和密钥"
        finally:
            self.ready.set()
            _SLOTS.release()

    def finish(self, abort):
        self.stop.set()
        if abort and self.control is not None:
            with suppress(OSError):
                self.control.shutdown(socket.SHUT_RDWR)


def _receive(upload, on_partial):
    deadline = monotonic() + _TIMEOUT
    budget = 1 << 20
    segment = 0
    prefix = text = ""
    final_json = False
    while not upload.stopped():
        if monotonic() >= deadline:
            raise ModelError("实时识别服务超时")
        if not upload.ready.wait(_POLL):
            continue
        if upload.error:
            raise ModelError(upload.error)
        try:
            message = upload.ws.recv(timeout=_POLL)
        except TimeoutError:
            continue
        except ConnectionClosedOK as closed:
            # Python streaming_server.py sends a final JSON after Done and
            # then closes normally, without the C++ server's Done! marker.
            if not final_json or closed.rcvd is None or closed.rcvd.code != 1000:
                raise ModelError(_INVALID) from None
            break
        if upload.stopped():
            return ""
        if message == "Done!":
            if not upload.eof.is_set():
                raise ModelError(_INVALID)
            break
        if not isinstance(message, str):
            raise ModelError(_INVALID)
        budget -= len(message.encode())
        if budget < 0:
            raise ModelError("实时识别服务响应过大")
        event = json.loads(message)
        if not isinstance(event, dict) or "error" in event or not isinstance(event.get("text"), str):
            raise ModelError(_INVALID)
        index = event.get("segment", 0)
        if type(index) is not int or index not in (segment, segment + 1):
            raise ModelError(_INVALID)
        if index != segment:
            segment, prefix = index, text
        current = (prefix + event["text"]).strip()
        if len(current) > 8192:
            raise ModelError(_INVALID)
        final_json = (upload.eof.is_set() and event.get("is_eof", True) is True
                      and event.get("is_final", True) is True)
        if current and current != text and on_partial and not upload.stopped():
            on_partial(current)
        text = current
    if upload.stopped():
        return ""
    if not text:
        raise ModelError(_INVALID)
    return text


def transcribe(endpoint, frames, *, cancel, on_partial=None) -> str:
    if cancel.is_set():
        return ""
    if not _SLOTS.acquire(blocking=False):
        raise ModelError("实时识别服务繁忙，请稍后再试")
    upload = _Upload(cancel)
    worker = threading.Thread(target=upload.run, args=(endpoint, frames), daemon=True, name="heybox-asr")
    try:
        worker.start()
    except RuntimeError:
        _SLOTS.release()
        raise ModelError("无法启动实时识别") from None
    result = ""
    try:
        result = _receive(upload, on_partial)
    except ModelError:
        if not cancel.is_set():
            raise
    except Exception:
        if not cancel.is_set():
            raise ModelError(_INVALID) from None
    finally:
        upload.finish(abort=not result or cancel.is_set())
    return "" if cancel.is_set() else result
