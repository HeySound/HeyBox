"""fnOS administrator panel. Bind only the private Unix socket."""
import http.server
import json
import os
from pathlib import Path
import signal
import socketserver
import subprocess
import sys
import threading

from . import settings
from .models import ModelError
from .music import MusicError
from .wakewords import WakeWordError

PREFIX = "/app/heybox"
ROOT = Path(__file__).parent
ASSETS = {"": ("index.html", "text/html"), "/": ("index.html", "text/html"),
          "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css")}


class PanelError(Exception):
    pass


class Worker:
    def __init__(self):
        self.process = None
        self.message = {"state": "麦克风已关闭", "detail": ""}
        self.lock = threading.RLock()

    def status(self):
        with self.lock:
            running = self.process is not None and self.process.poll() is None
            return {**self.message, "running": running}

    def _watch(self, child):
        with child.stdout:
            for line in child.stdout:
                try:
                    data = json.loads(line)
                    if not (isinstance(data, dict) and set(data) == {"state", "detail"}
                            and all(isinstance(v, str) for v in data.values())):
                        continue
                except (ValueError, RecursionError):
                    continue
                with self.lock:
                    if child is self.process:
                        self.message = data
        child.wait()
        with self.lock:
            if child is self.process:
                if self.message["state"] != "未启动":
                    self.message = {"state": "运行中断", "detail": "请检查音频设备和运行库"}
                child.stdin.close()
                self.process = None

    def start(self):
        with self.lock:
            if self.status()["running"]:
                return
            child = subprocess.Popen([sys.executable, "-m", "heybox", "listen"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL)
            self.process = child
            self.message = {"state": "正在打开设备", "detail": ""}
            threading.Thread(target=self._watch, args=(child,), daemon=True).start()

    def stop(self):
        with self.lock:
            child, self.process = self.process, None
            self.message = {"state": "麦克风已关闭", "detail": ""}
            if child is not None:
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
            if route == "/state":
                return self.send(self.server.worker.status())
            if route == "/settings":
                return self.send(settings.public(settings.load()))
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
        if route == "/ping":
            settings.music(settings.load()).ping()
            return {"ok": True}
        if route == "/agent-check":
            client = settings.agent(settings.load())
            if client is None:
                raise PanelError("请先选择并保存 OpenClaw")
            client.check()
            return {"ok": True}
        with worker.lock:
            if route == "/save":
                if worker.status()["running"]:
                    raise PanelError("请先关闭麦克风再修改配置")
                cfg = settings.merge(settings.load(), payload)
                settings.save(cfg)
                return settings.public(cfg)
            if route == "/start":
                settings.load()
                worker.start()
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
