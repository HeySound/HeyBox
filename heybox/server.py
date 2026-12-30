"""fnOS administrator panel. Bind only the private Unix socket."""
import http.server
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
from secrets import token_hex
import signal
import socketserver
import subprocess
import sys
import threading
from time import monotonic

from . import builtin_music, mixer, network, settings, weather
from .models import ModelError
from .music import MusicError
from .turns import valid_turn
from .wakewords import WakeWordError

PREFIX = "/app/heybox"
ROOT = Path(__file__).parent
ASSETS = {"": ("index.html", "text/html"), "/": ("index.html", "text/html"),
          "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css")}
PROBE_NUMBERS = {"volume", "capture_ms", "peak", "rms", "chat_ms", "floor_rms", "correlation", "lag_ms"}
PROBE_FLAGS = {"config_ok", "digital_wake", "digital_question", "devices_opened", "devices_closed",
               "stimulus_played", "capture_complete", "acoustic_wake", "acoustic_question",
               "reference_found", "rechecked", "aligned_wake", "aligned_question",
               "chat_attempted", "chat_ok", "answer_tts", "answer_played"}


class PanelError(Exception):
    pass


def valid_mic_reading(data, words):
    if not isinstance(data, dict) or data.keys() != {
            "ms", "peak", "level", "rms", "speech_ms", "clipped_ms", "hits", "boosted_hits"}:
        return False
    return (all(type(v) is int and v >= 0 for v in data.values())
            and data["ms"] <= 8000 and max(data["hits"], data["boosted_hits"]) < 1 << words
            and all(data[k] % 20 == 0 and data[k] <= data["ms"]
                    for k in ("ms", "speech_ms", "clipped_ms"))
            and max(data["level"], data["rms"]) <= data["peak"] <= 32768)


def valid_tone_report(data, *, limit=15, frames=76800):
    if not isinstance(data, dict):
        return False
    flags = {"played", "pcm_active", "hw_moved"}
    if data.keys() != flags | {"peak", "frames", "mixer_mute", "mixer_percent"}:
        return False
    return (all(type(data[key]) is bool for key in flags)
            and type(data["peak"]) is int and 0 <= data["peak"] <= 32768 * limit // 100
            and type(data["frames"]) is int and 0 <= data["frames"] <= frames
            and (not data["played"] or data["peak"] > 0 and data["frames"] > 0)
            and (data["mixer_mute"] is None or type(data["mixer_mute"]) is bool)
            and (data["mixer_percent"] is None
                 or type(data["mixer_percent"]) is int and 0 <= data["mixer_percent"] <= 100))


def valid_library_report(data, play):
    """Reject unexpected metadata before passing diagnostics to the panel."""
    flags = {"found", "searched", "decoded", "played"}
    optional = {"retried", "retry_stage", "timings_ms"}
    if (not isinstance(data, dict) or data.keys() - flags - optional != {"seconds"}
            or not all(type(data.get(k)) is bool for k in flags)
            or type(data.get("retried", False)) is not bool
            or type(data["seconds"]) not in (float, int) or not 0 <= data["seconds"] <= 3
            or (data["played"] and (not play or not data["decoded"]))
            or (not data["found"] and (data["searched"] or data["decoded"]))):
        return False
    if "timings_ms" not in data:
        return "retry_stage" not in data
    times = data["timings_ms"]
    required = {"session", "list"}
    if data["found"]:
        required.update(("search", "download", "decode"))
    if not (isinstance(times, dict) and times.keys() == required
            and all(type(ms) is int and 0 <= ms <= 65000 for ms in times.values())):
        return False
    if data.get("retried"):
        return data.get("retry_stage") in ("list", "search") and data["retry_stage"] in times
    return "retry_stage" not in data


class Worker:
    def __init__(self):
        self.process = None
        self.start_timer = None
        self.probe = None
        self.mic_reading = None
        self.mic_id = None
        self.wake_count = 0
        self.turns = []
        self.message = {"state": "麦克风已关闭", "detail": ""}
        self.lock = threading.RLock()
        # Serialize editors without holding the stdout reader's lock during an audio change.
        self.edit = threading.Lock()
        self.testing_chat = threading.Lock()
        self.revision = token_hex(16)
        # An explicit stop invalidates delayed start requests, even if the
        # settings never changed. It must not invalidate an open settings form.
        self.stops = 0
        self.applied = threading.Event()
        self.accepted = False
        self.pending = None

    def status(self):
        with self.lock:
            if self.probe is not None:
                if self.mic_reading is not None:
                    return {"running": True, "revision": self.revision, "state": "麦克风自检",
                            "detail": "", "testing": True, "mic_check": self.mic_reading, "mic_id": self.mic_id}
                return {"running": True, "revision": self.revision, "state": "正在自检",
                        "detail": "", "testing": True}
            running = self.process is not None and self.process.poll() is None
            return {**self.message, "running": running, "revision": self.revision, "stops": self.stops,
                    "turns": list(self.turns) if running else [],
                    "wake_count": self.wake_count if running else 0}

    def public(self):
        with self.lock:
            return {**settings.public(settings.load()), "revision": self.revision}

    def music_action(self, operation, payload):
        if operation in ("status", "certificate"):
            return builtin_music.manage(operation, payload)
        with self._reserve_edit():
            if operation in ("bind", "unbind"):
                if self.status()["running"]:
                    raise PanelError("请先关闭麦克风并结束自检，再更改音乐绑定")
                return builtin_music.manage(operation, payload)
            voice = operation == "voice"
            tone = voice or operation == "tone"
            if not isinstance(payload, dict):
                raise PanelError("音乐请求参数无效")
            if voice:
                if (payload.keys() != {"revision", "volume"} or payload["revision"] != self.revision
                        or type(payload["volume"]) is not int or payload["volume"] not in (15, 30, 50)):
                    raise PanelError("请刷新并检查已保存的音箱和试听音量")
            elif (operation not in ("tone", "check")
                  or (payload.keys() != {"speaker"} if tone else bool(payload.keys() - {"play", "speaker"}))):
                raise PanelError("音乐请求参数无效")
            play = tone or payload.get("play", False)
            if type(play) is not bool or ("speaker" in payload and not play):
                raise PanelError("试听参数无效")
            cmd = [sys.executable, "-m", "heybox.music_check"]
            data = b""
            if play:
                if self.status()["running"]:
                    raise PanelError("请先关闭麦克风并结束自检，再试听")
                cfg = settings.load()
                speaker = payload.get("speaker", cfg["speaker"])
                if not isinstance(speaker, str) or not speaker or len(speaker) > 512 or not speaker.isprintable():
                    raise PanelError("请先选择试听音箱")
                if voice:
                    cmd.append("--voice")
                    preview = {"speaker": speaker, "volume": cfg["volume"], "limit": payload["volume"]}
                    if cfg.get("local_voice") == "luchuan":
                        preview["local_voice"] = "luchuan"
                    data = json.dumps(preview).encode()
                else:
                    cmd.append("--tone" if tone else "--preview")
                    data = speaker.encode()
            try:
                child = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       timeout=20 if voice else 12 if tone else 65)
            except subprocess.TimeoutExpired:
                if voice:
                    raise PanelError("人声试听超时，已停止输出") from None
                if tone:
                    raise PanelError("提示音测试超时，已停止输出") from None
                raise PanelError("曲库检查超时，请稍后再试") from None
            if not child.returncode:
                try:
                    result = json.loads(child.stdout)
                    if isinstance(result, dict) and result.keys() == {"error"} and isinstance(result["error"], str):
                        raise PanelError(result["error"])
                    if voice:
                        if valid_tone_report(result, limit=min(cfg["volume"], payload["volume"]), frames=216000):
                            return result
                        raise PanelError("人声试听未返回有效的输出状态")
                    if tone:
                        if valid_tone_report(result):
                            return result
                        raise PanelError("提示音测试未返回有效的输出状态")
                    if valid_library_report(result, play):
                        return result
                except (ValueError, TypeError, RecursionError):
                    pass
            if voice:
                raise PanelError("人声试听未完成，请检查音箱连接、占用和播放权限")
            if tone:
                raise PanelError("提示音测试未完成，请检查音箱连接、占用和播放权限")
            raise PanelError("曲库检查未完成，请检查音乐服务和解码环境")

    def check_voice(self, payload):
        """Probe a selected built-in voice without saving it or starting a microphone."""
        with self._reserve_edit():
            if (not isinstance(payload, dict) or payload.keys() != {"revision", "local_voice"}
                    or payload["revision"] != self.revision or payload["local_voice"] not in ("vits", "luchuan")):
                raise PanelError("请刷新面板并重新选择内置音色")
            if self.status()["running"]:
                raise PanelError("请先关闭麦克风并结束自检，再检查合成")
            voice = payload["local_voice"]
            try:
                child = subprocess.run([sys.executable, "-m", "heybox.music_check", "--synthesis"],
                                       input=voice.encode("ascii"), stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, timeout=20)
                result = json.loads(child.stdout) if not child.returncode else None
                if (isinstance(result, dict) and result.keys() == {"voice", "rate", "duration_ms", "elapsed_ms"}
                        and result["voice"] == voice
                        and all(type(result[k]) is int for k in ("rate", "duration_ms", "elapsed_ms"))
                        and result["rate"] == (24000 if voice == "luchuan" else 8000)
                        and 500 <= result["duration_ms"] <= 10000 and 0 <= result["elapsed_ms"] <= 20000):
                    return result
            except subprocess.TimeoutExpired:
                raise PanelError("静音检查超时，请稍后重试") from None
            except (OSError, ValueError, TypeError, RecursionError):
                pass
            raise PanelError("本地合成检查失败，请检查应用包或换用另一种音色")

    def test_chat(self, payload):
        """Use a fresh client for two fixed prompts. Do not disturb the audio worker."""
        if not self.testing_chat.acquire(blocking=False):
            raise PanelError("已有问答测试正在进行")
        try:
            with self.lock:
                if payload != {"revision": self.revision}:
                    raise PanelError("请刷新并检查已保存的问答设置")
                cfg = settings.load()
                if cfg["dialog"] != "model":
                    raise PanelError("请先选择并保存直连模型")
                client = settings.models(cfg)
            def ask(prompt):
                if cfg["duplex"] and cfg["stream_chat"]:
                    return "".join(client.reply_stream(prompt, cancel=threading.Event()))
                return client.reply(prompt)

            try:
                started = monotonic()
                ask("我给小猫起名叫栗子。请只回答“记住了”。")
                first = monotonic()
                with self.lock:
                    if payload["revision"] != self.revision:
                        raise PanelError("设置已更改，已取消追问")
                answer = ask("我给小猫起了什么名字？只回答名字。")
                return {"matched": answer.rstrip("。！.!") == "栗子",
                        "first_ms": round((first - started) * 1000),
                        "followup_ms": round((monotonic() - first) * 1000)}
            finally:
                client.reset()
        finally:
            self.testing_chat.release()

    def _ack(self, child, accepted):
        with self.lock:
            if child is self.pending:
                self.pending = None
                self.accepted = accepted
                self.applied.set()

    def sound_info(self, payload):
        with self.lock:
            if payload != {"revision": self.revision}:
                raise PanelError("请刷新并核对已保存的设备")
            cfg = settings.load()
        return mixer.inspect(cfg)

    @contextmanager
    def _reserve_edit(self):
        # Never queue an action behind a long diagnostic or a live reload.
        if not self.edit.acquire(blocking=False):
            raise PanelError("正在应用设置或检查音乐，请稍后再试")
        try:
            yield
        finally:
            self.edit.release()

    def start_from_panel(self, payload):
        with self._reserve_edit(), self.lock:
            # Empty requests come from an older, still-open panel.
            if payload != {} and (not isinstance(payload, dict)
                                  or type(payload.get("stops")) is not int
                                  or payload != {"revision": self.revision, "stops": self.stops}):
                raise PanelError("麦克风状态或设置已变化，请刷新后再开启")
            settings.load()
            self.start()
            return self.status()

    def test_microphone(self, payload):
        """Publish numeric progress only while this one capture helper owns the mic."""
        if not self.testing_chat.acquire(blocking=False):
            raise PanelError("已有测试正在进行")
        child = watchdog = None
        expired = threading.Event()

        def expire():
            with self.lock:
                if child is self.probe and child.poll() is None:
                    expired.set()
                    child.kill()

        try:
            with self._reserve_edit(), self.lock:
                if payload != {"revision": self.revision} or self.status()["running"]:
                    raise PanelError("请先关麦，刷新并核对已保存的麦克风")
                cfg = settings.load()
                if not cfg["mic"]:
                    raise PanelError("请先选择具体的麦克风并应用更改")
                args = {k: cfg[k] for k in ("mic", "wake")}
                child = subprocess.Popen([sys.executable, "-m", "heybox.mic_check"],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL)
                self.probe, self.mic_reading, self.mic_id = child, {}, token_hex(8)
                watchdog = threading.Timer(19, expire)
                watchdog.daemon = True
                watchdog.start()
                with child.stdin:
                    child.stdin.write(json.dumps(args).encode())
            result = None
            with child.stdout:
                for line in child.stdout:
                    with self.lock:
                        if self.probe is not child:
                            break
                        event = json.loads(line)
                        if isinstance(event, dict) and event.keys() == {"finished"}:
                            result = event["finished"]
                            break
                        if not valid_mic_reading(event, len(cfg["wake"])):
                            raise PanelError("麦克风自检数据无效")
                        self.mic_reading = event
            child.wait()
            with self.lock:
                if self.probe is not child:
                    raise PanelError("麦克风自检已停止")
                if expired.is_set():
                    raise PanelError("麦克风自检超时，已停止")
                if child.returncode == 3:
                    raise PanelError("找不到已保存的麦克风，请刷新设备并重新选择")
                if child.returncode == -signal.SIGALRM:
                    raise PanelError("打开或读取设备超时，请检查连接和设备占用")
                if (child.returncode or not valid_mic_reading(result, len(cfg["wake"]))
                        or not result["ms"]):
                    raise PanelError("未完成收音，请检查麦克风连接、权限和设备占用")
                return result
        except (OSError, ValueError, RecursionError):
            raise PanelError("麦克风自检未完成，请检查音频设备和唤醒模型") from None
        finally:
            if watchdog:
                watchdog.cancel()
            with self.lock:
                if child is not None and self.probe is child:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
                    self.probe = self.mic_reading = self.mic_id = None
            if child is not None:
                with suppress(OSError):
                    child.stdout.close()
            self.testing_chat.release()

    def test_audio(self, payload):
        """Keep the probe isolated from the live worker and all user conversations."""
        if not self.testing_chat.acquire(blocking=False):
            raise PanelError("已有测试正在进行")
        child = None
        try:
            with self._reserve_edit(), self.lock:
                if payload != {"revision": self.revision} or self.status()["running"]:
                    raise PanelError("请先关麦，刷新并核对已保存的设备设置")
                cfg = settings.load()
                if (not cfg["mic"] or not cfg["speaker"] or cfg["dialog"] != "model"
                        or not cfg["local_asr"] or not cfg["local_tts"]
                        or not set(cfg["wake"]).intersection(settings.WORDS)):
                    raise PanelError("请保存麦克风、音箱、预设唤醒词、内置识别与合成及直连模型")
                child = subprocess.Popen([sys.executable, "-m", "heybox.probe"],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL)
                self.probe = child
            try:
                result, _ = child.communicate(timeout=95)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate()
                raise PanelError("自检超时，已停止并释放设备") from None
            with self.lock:
                if self.probe is not child:
                    raise PanelError("自检已停止")
            if not child.returncode:
                try:
                    report = json.loads(result)
                    if (isinstance(report, dict) and report.keys() == PROBE_FLAGS | PROBE_NUMBERS
                            and all(type(report[k]) is bool for k in PROBE_FLAGS)
                            and all(type(report[k]) is int and report[k] >= 0 for k in PROBE_NUMBERS)):
                        return report
                except ValueError:
                    pass
            raise PanelError("自检未完成，请检查音频设备和模型运行库")
        finally:
            with self.lock:
                if child is not None and self.probe is child:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
                    self.probe = None
            self.testing_chat.release()

    def reload(self):
        with self.lock:
            child = self.process
            if child is None or child.poll() is not None:
                raise PanelError("音频服务已停止，请刷新后重试")
            self.pending = child
            self.applied.clear()
            try:
                child.stdin.write(b"reload\n")
                child.stdin.flush()
            except (ValueError, OSError):
                self.pending = None
                self.stop()
                raise PanelError("音频服务连接中断，设置未更改") from None
        # A running question finishes before the next change is picked up.
        if not self.applied.wait(timeout=150):
            self.stop()
            raise PanelError("等待应用设置超时，麦克风已关闭，原设置保留")
        if not self.accepted:
            raise PanelError("无法应用新设置，已保留原配置。请检查设备连接和使用权限")

    def update(self, data):
        if not isinstance(data, dict):
            raise PanelError("配置格式不正确")
        with self._reserve_edit():
            with self.lock:
                if self.probe is not None:
                    raise PanelError("自检结束后再修改设置")
                running = self.status()["running"]
                if (running or "revision" in data) and data.get("revision") != self.revision:
                    raise PanelError("设置已更新，请刷新后重新编辑")
                old = settings.load()
                cfg = settings.merge(old, {k: v for k, v in data.items() if k != "revision"})
                changed = {key for key in cfg if cfg[key] != old[key]}
                if not changed:
                    return self.public()
                if "network" in changed and cfg["network"] and cfg["network"] not in network.interfaces():
                    raise PanelError("所选网卡不可用，请刷新设备或选择自动")
                live = running and bool(changed - {"autorun"})
                if not live:
                    settings.save(cfg)
                    self.revision = token_hex(16)
                    return self.public()
            # The worker reads a private candidate. Concurrent probes see only committed settings.
            settings.save(cfg, candidate=True)
            try:
                self.reload()
                with self.lock:
                    try:
                        os.replace(settings.pending_path(), settings.path())
                    except OSError:
                        self.stop()  # Never leave the worker using uncommitted credentials.
                        raise PanelError("保存设置失败，麦克风已关闭，请检查可用空间") from None
                    self.revision = token_hex(16)
                    return self.public()
            finally:
                settings.pending_path().unlink(missing_ok=True)

    def _watch(self, child):
        with child.stdout:
            for line in child.stdout:
                try:
                    data = json.loads(line)
                    if isinstance(data, dict) and set(data) == {"turn"}:
                        with self.lock:
                            if child is self.process and valid_turn(data["turn"]):
                                self.turns.insert(0, {**data["turn"], "number": self.wake_count})
                                del self.turns[12:]
                        continue
                    if (isinstance(data, dict) and set(data) == {"applied"}
                            and type(data["applied"]) is bool):
                        self._ack(child, data["applied"])
                        continue
                    if not (isinstance(data, dict) and set(data) == {"state", "detail"}
                            and all(isinstance(v, str) for v in data.values())):
                        continue
                except (ValueError, RecursionError):
                    continue
                with self.lock:
                    if child is self.process:
                        self._clear_start_timer()
                        # Both live turn implementations emit this once per
                        # accepted wake. Timers and diagnostics use other states.
                        if data["state"] in ("正在聆听", "请在提示音后说话"):
                            self.wake_count += 1
                        self.message = data
        child.wait()
        with self.lock:
            self._ack(child, False)
            if child is self.process:
                self._clear_start_timer()
                if self.message["state"] != "未启动":
                    self.message = {"state": "运行中断", "detail": "请检查音频设备和运行库"}
                with suppress(OSError, ValueError):
                    child.stdin.close()
                self.process = None
                self.wake_count = 0
                self.turns.clear()

    def _clear_start_timer(self):
        if self.start_timer is not None:
            self.start_timer.cancel()
            self.start_timer = None

    def _start_expired(self, child):
        # ALSA may block opening an occupied device before audio callbacks exist.
        with self.lock:
            if self.process is child and self.start_timer is not None:
                self.stop()
                self.message = {"state": "未启动", "detail": "打开设备超时，请检查声卡占用和连接"}

    def start(self):
        with self.lock:
            if self.status()["running"]:
                return
            child = subprocess.Popen([sys.executable, "-m", "heybox", "listen"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL)
            self.process = child
            self.wake_count = 0
            self.turns.clear()
            self.message = {"state": "正在打开设备", "detail": ""}
            self._clear_start_timer()
            self.start_timer = threading.Timer(20, self._start_expired, args=(child,))
            self.start_timer.daemon = True
            self.start_timer.start()
            threading.Thread(target=self._watch, args=(child,), daemon=True).start()

    def stop(self):
        with self.lock:
            self.stops += 1
            if self.probe is not None:
                self.probe.kill()
                self.probe.wait()
                self.probe = None
                self.mic_reading = self.mic_id = None
            self._clear_start_timer()
            child, self.process = self.process, None
            self.wake_count = 0
            self.turns.clear()
            self.message = {"state": "麦克风已关闭", "detail": ""}
            if child is not None:
                self._ack(child, False)
                with suppress(OSError, ValueError):
                    child.stdin.close()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def get_devices():
    try:
        result = subprocess.run([sys.executable, "-m", "heybox", "devices"],
                                timeout=10, check=True, capture_output=True)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise PanelError("无法枚举设备，请核对声卡权限和运行库") from None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def send(self, value, code=200, mime="application/json"):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        if mime == "application/zip":
            self.send_header("Content-Disposition", 'attachment; filename="heybox-music-source.zip"')
            self.send_header("Content-Type", mime)
        else:
            self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def dispatch(self, write):
        path = self.path.partition("?")[0]
        if not write and path == PREFIX + "/health":
            return self.send(b"ok", mime="text/plain")
        uid = self.headers.get_all("X-Trim-Userid", [])
        if (len(uid) != 1 or not uid[0].isascii() or not uid[0].isdigit()
                or self.headers.get_all("X-Trim-Isadmin") != ["true"]):
            return self.send({"error": "需要飞牛管理员身份"}, 403)
        if not path.startswith(PREFIX + "/") and path != PREFIX:
            return self.send({}, 404)
        route = path[len(PREFIX):]
        if write and (self.headers.get_content_type() != "application/json"
                      or self.headers.get("X-HeyBox") != "1"
                      or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            return self.send({"error": "拒绝跨站请求"}, 403)
        try:
            if write:
                length = int(self.headers.get("Content-Length", "-1"))
                if not 0 <= length <= 32768:
                    return self.send({}, 413)
                payload = json.loads(self.rfile.read(length))
                return self.send(self.action(route, payload))
            if route in ASSETS:
                filename, mime = ASSETS[route]
                return self.send((ROOT / filename).read_bytes(), mime=mime)
            if route == "/music-source":
                return self.send((ROOT.parent / "notices/heybox-music-source.zip").read_bytes(),
                                 mime="application/zip")
            if route == "/state":
                return self.send(self.server.worker.status())
            if route == "/settings":
                return self.send(self.server.worker.public())
            if route == "/network":
                return self.send(network.interfaces())
            if route == "/devices":
                return self.send(get_devices())
            return self.send({}, 404)
        except (PanelError, MusicError, ModelError, WakeWordError) as error:
            return self.send({"error": str(error)}, 400)
        except (ValueError, TypeError, RecursionError):
            return self.send({"error": "配置内容无效，请核对字段和格式"}, 400)
        except OSError:
            return self.send({"error": "请检查应用文件与目录权限"}, 500)

    def action(self, route, payload):
        worker = self.server.worker
        if route in ("/music-status", "/music-certificate", "/music-bind", "/music-unbind", "/music-check", "/music-tone"):
            return worker.music_action(route.removeprefix("/music-"), payload)
        if route == "/weather-check":
            cfg = settings.load()
            if not cfg["weather_city"]:
                raise PanelError("请先保存天气城市")
            forecast = weather.Weather(cfg["weather_city"], cfg["network"])
            return {"report": forecast.report("", "今天")}
        if route == "/ping":
            settings.music(settings.load()).ping()
            return {"ok": True}
        if route == "/model-dialogue":
            return worker.test_chat(payload)
        if route == "/audio-check":
            return worker.test_audio(payload)
        if route == "/sound-info":
            return worker.sound_info(payload)
        if route == "/speaker-check":
            return worker.music_action("voice", payload)
        if route == "/voice-check":
            return worker.check_voice(payload)
        if route == "/mic-check":
            return worker.test_microphone(payload)
        if route == "/mic-cancel":
            with worker.lock:
                if (worker.mic_id is None or
                        payload != {"revision": worker.revision, "mic_id": worker.mic_id}):
                    raise PanelError("请刷新检查当前麦克风状态")
                if worker.mic_reading is not None:
                    worker.stop()
            return worker.status()
        if route == "/audio-cancel":
            with worker.lock:
                if worker.probe is not None:
                    worker.stop()
            return worker.status()
        if route == "/model-check":
            cfg = settings.load()
            if cfg["dialog"] != "model":
                raise PanelError("请先选择并保存直连模型")
            endpoint = settings.models(cfg).chat
            try:
                models = json.loads(endpoint.list_models("对话模型"))["data"]
                if not isinstance(models, list):
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError):
                raise PanelError("服务未返回兼容的模型列表，请检查基址和 /v1 路径") from None
            return {"matched": any(isinstance(m, dict) and m.get("id") == endpoint.model for m in models)}
        if route == "/agent-check":
            client = settings.agent(settings.load())
            if client is None:
                raise PanelError("请先选择并保存 OpenClaw")
            client.check()
            return {"ok": True}
        if route == "/save":
            return worker.update(payload)
        if route == "/start":
            return worker.start_from_panel(payload)
        elif route == "/stop":
            worker.stop()
        else:
            raise PanelError("未知操作")
        return worker.status()


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, address, worker):
        self.worker = worker
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        pass  # Never write raw request information or stack traces to fnOS logs.


def serve():
    os.umask(0o077)
    if not Path.cwd().samefile(os.environ["TRIM_APPDEST"]):
        raise SystemExit("请从应用安装目录启动")
    socket = Path("app.sock")
    worker = Worker()
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    with Server(str(socket), worker) as server:
        socket.chmod(0o600)
        try:
            settings.pending_path().unlink(missing_ok=True)
            try:
                if settings.load()["autorun"]:
                    worker.start()
            except (ValueError, OSError, ModelError, MusicError):
                worker.message = {"state": "麦克风已关闭", "detail": "请检查应用配置"}
            server.timeout = 0.25
            while not stopping.is_set():
                server.handle_request()
        finally:
            worker.stop()
            socket.unlink(missing_ok=True)
