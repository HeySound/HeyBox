"""Run the UI on loopback with fake identity, devices and services. Never install this on fnOS."""
import os
from http.server import ThreadingHTTPServer
from tempfile import TemporaryDirectory
from unittest.mock import patch

from heybox import server, settings

DEVICES = {"mic": ["USB 会议麦克风", "内置麦克风"],
           "speaker": ["USB 音箱", "USB DAC · 耳机输出", "不可用的音箱"]}


class Preview(server.Worker):
    active = False
    gain = 35
    bound = False

    def status(self):
        return dict(self.message, running=self.active, revision=self.revision)

    def music_action(self, operation, payload):
        # Keep the preview independent of the bundled helper, real music and audio devices.
        if not isinstance(payload, dict):
            raise server.PanelError("音乐请求参数无效")
        if operation == "certificate":
            return {"spki": "0123456789abcdef" * 4}
        if operation in ("bind", "unbind"):
            if self.active:
                raise server.PanelError("请先关闭麦克风")
            self.bound = operation == "bind"
        if operation in ("status", "bind", "unbind"):
            return {"bound": self.bound}
        if operation == "tone":
            if self.active or payload.get("speaker") not in DEVICES["speaker"]:
                raise server.PanelError("请先关闭麦克风并选择试听音箱")
            return dict(played=True, peak=3200, frames=48000, pcm_active=True, hw_moved=True,
                        mixer_mute=False, mixer_percent=40)
        if operation == "check":
            play = payload.get("play", False)
            if type(play) is not bool:
                raise server.PanelError("试听参数无效")
            if play and (self.active or payload.get("speaker") not in DEVICES["speaker"]):
                raise server.PanelError("请先关闭麦克风并选择试听音箱")
            return {"found": True, "searched": True, "decoded": True, "seconds": 3, "played": play}
        raise server.PanelError("未知音乐操作")

    def start(self):
        self.active = True
        self.gain = settings.load()["volume"]
        self.message = {"state": f"等待唤醒 · 音乐{self.gain}%", "detail": ""}

    def reload(self):
        config = settings.load(candidate=True)
        if config["speaker"] == "不可用的音箱":
            raise server.PanelError("无法应用新设置，已保留原配置。请检查设备连接和使用权限")
        if config["volume"] != settings.load()["volume"]:
            self.gain = config["volume"]
        if " · " in self.message["state"]:
            self.message["state"] = self.message["state"].split(" · ")[0] + f" · 音乐{self.gain}%"

    def stop(self):
        self.active = False
        self.message = {"state": "麦克风已关闭", "detail": ""}


class Handler(server.Handler):
    def dispatch(self, write):
        self.headers["X-Trim-Userid"] = "42"
        self.headers["X-Trim-Isadmin"] = "true"
        if self.path.startswith("/favicon"):
            return self.send(b"", 204)
        return super().dispatch(write)

    def action(self, route, data):
        if route == "/weather-check":
            return {"report": settings.load()["weather_city"] + "今天多云。"}
        if route == "/model-check":
            return {"matched": True}
        if route == "/model-dialogue":
            return {"matched": True, "first_ms": 2450, "followup_ms": 1810}
        if route == "/audio-check":
            return {**dict.fromkeys(server.PROBE_FLAGS, True), "volume": 15,
                    "capture_ms": 5600, "peak": 1250, "rms": 130, "chat_ms": 2400,
                    "floor_rms": 12, "lag_ms": 180, "correlation": 560, "rechecked": False,
                    "aligned_wake": False, "aligned_question": False}
        if route in ("/ping", "/agent-check"):
            return {"ok": True}
        if route == "/preview":
            worker = self.server.worker
            state, text = {
                "playing": ("正在播放音乐 · 音乐25%", ""),
                "paused": ("音乐已暂停 · 音乐25%", ""),
                "speaking": ("正在回答", ""),
                "error": ("未启动", "找不到已选音频设备，请重新选择"),
                "idle": ("等待唤醒 · 音乐35%", ""),
            }[data["mode"]]
            worker.active = not text
            worker.message = {"state": state, "detail": text}
            return worker.status()
        return super().action(route, data)


def main():
    net = {"eth0": "192.0.2.20", "enp2s0": "192.0.2.32"}
    with TemporaryDirectory() as tmp, patch.dict(os.environ, TRIM_PKGETC=tmp), \
            patch.object(server, "get_devices", return_value=DEVICES), \
            patch.object(server.network, "interfaces", return_value=net), \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        settings.save(settings.merge(settings.DEFAULTS, {
            "mic": DEVICES["mic"][0], "speaker": DEVICES["speaker"][0], "network": "eth0"}))
        httpd.worker = Preview()
        print(f"http://127.0.0.1:{httpd.server_port}/app/heybox", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
