"""Optional OpenClaw voice session. No shared main channel or local tool execution."""
import json
import re
from secrets import token_hex
from time import monotonic

from .models import Endpoint, ModelError, _text


class OpenClaw:
    def __init__(self, endpoint: Endpoint):
        if (not re.fullmatch(r"openclaw/[a-z][a-z0-9_-]{0,63}", endpoint.model)
                or endpoint.model in {"openclaw/default", "openclaw/main"}):
            raise ModelError("请指定独立的语音助手，例如 openclaw/heybox")
        if not endpoint.api_key:
            raise ModelError("请设置独立语音网关的访问凭据")
        self.endpoint = endpoint
        self.reset()

    def reset(self):
        self._session = None
        self._deadline = 0

    def check(self):
        # Check the actual route on every question. Do not fall back to the default agent.
        data = self.endpoint.list_models()
        try:
            entries = json.loads(data)["data"]
            if isinstance(entries, list) and any(isinstance(m, dict) and
                    m.get("id") == self.endpoint.model for m in entries):
                return
        except (ValueError, TypeError, KeyError, RecursionError):
            pass
        raise ModelError("网关未列出指定的语音助手，请检查目标和 HTTP 接口")

    def reply(self, text: str) -> str:
        if not text.strip() or text.lstrip().startswith(("/", "／", "!", "！")):
            raise ModelError("请直接说问题，语音入口不支持网关命令")
        self.check()
        if not self._session or monotonic() >= self._deadline:
            self._session = "heybox-" + token_hex(16)
        body = json.dumps({
            "model": self.endpoint.model, "user": self._session, "stream": False,
            "messages": [{"role": "user", "content": text}],
        }).encode()
        data = self.endpoint.post("语音助手", "/chat/completions", body, "application/json")
        answer = _text(data, "语音助手", "choices", 0, "message", "content")
        self._deadline = monotonic() + 300
        return answer
