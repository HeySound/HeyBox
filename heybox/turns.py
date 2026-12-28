"""Bounded per-wake timing. No transcript, audio, device names or exception text."""
from time import monotonic


ROUTES = {"待识别", "本地指令", "天气", "音乐控制", "随机点歌", "曲库点歌", "AI 问答", "助手", "未匹配"}
RESULTS = {"已处理", "未收到语音", "识别未完成", "音频异常", "音乐处理失败", "处理失败", "已打断"}
TIMES = {"prefix_ms", "capture_ms", "finish_ms", "total_ms"}


def valid_turn(data):
    return (isinstance(data, dict) and data.keys() == TIMES | {"route", "result"}
            and isinstance(data["route"], str) and data["route"] in ROUTES
            and isinstance(data["result"], str) and data["result"] in RESULTS
            and all(type(data[k]) is int and 0 <= data[k] <= 600_000 for k in TIMES)
            and data["prefix_ms"] <= 480
            and data["capture_ms"] + data["finish_ms"] <= data["total_ms"])


class Turn:
    def __init__(self):
        self.start = monotonic()
        self.prefix_ms = self.capture_ms = self.finish_ms = 0
        self.route = "待识别"

    def elapsed(self):
        return round((monotonic() - self.start) * 1000)

    def captured(self, recorder):
        self.capture_ms = self.elapsed()
        self.prefix_ms = recorder.prefix_ms

    def recognized(self):
        self.finish_ms = max(0, self.elapsed() - self.capture_ms)
        self.route = "本地指令"

    def send(self, status, result):
        data = dict(prefix_ms=self.prefix_ms, capture_ms=self.capture_ms,
                    finish_ms=self.finish_ms, total_ms=self.elapsed(),
                    route=self.route, result=result)
        if valid_turn(data):
            status("本轮统计", data)
