"""fnOS lifecycle control. Run from the package directory via cmd/main."""
import fcntl
import http.client
import os
from pathlib import Path
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

TMP = Path(os.environ["TRIM_PKGTMP"])
PID = TMP / "heybox.pid"
SOCK = Path("app.sock")
COMMAND = [sys.executable, "-m", "heybox", "serve"]


def identity(pid):
    """Include process creation time, since a stale PID can belong to another app."""
    if pid <= 1:
        return None
    if sys.platform == "darwin":  # Local lifecycle smoke test, no /proc on macOS.
        ps = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "lstart=,command="],
                            capture_output=True, text=True)
        line = ps.stdout.strip()
        return line if ps.returncode == 0 and line.endswith(" -m heybox serve") else None
    proc = Path("/proc") / str(pid)
    try:
        if (proc.stat().st_uid != os.geteuid() or not (proc / "cwd").samefile(".")
                or not (proc / "exe").samefile(sys.executable)
                or (proc / "cmdline").read_bytes().split(b"\0")[1:] != [b"-m", b"heybox", b"serve", b""]):
            return None
        # Field 22 after skipping PID and the parenthesised process name.
        return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def running():
    try:
        info = PID.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_size > 4096:
            raise RuntimeError("进程记录类型、所有者或大小异常")
        pid_text, mark = PID.read_text().strip().split(" ", 1)
        pid = int(pid_text)
        if 1 < pid < 2**31 and identity(pid) == mark:
            return pid
    except (FileNotFoundError, ValueError):
        pass
    return None


def healthy(pid):
    if not pid:
        return False
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(0.5)
            client.connect(str(SOCK))
            if sys.platform == "linux":
                peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                owner, uid, _ = struct.unpack("iII", peer)
                if (owner, uid) != (pid, os.geteuid()):
                    return False
            client.sendall(b"GET /app/heybox/health HTTP/1.0\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            with http.client.HTTPResponse(client) as response:
                response.begin()
                return response.status == 200 and response.read(8).strip() == b"ok"
    except (OSError, http.client.HTTPException):
        return False


def clear_stale_socket():
    try:
        entry = SOCK.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.geteuid():
        raise RuntimeError("网关路径已被其他文件占用")
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(0.5)
        try:
            client.connect(str(SOCK))
        except ConnectionRefusedError:
            SOCK.unlink(missing_ok=True)
            return
    raise RuntimeError("已有服务正在使用网关套接字")


def start():
    if sys.platform == "linux" and not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
        raise RuntimeError("Python 运行环境不支持 pidfd，无法安全控制进程")
    pid = running()
    if pid:
        if healthy(pid):
            return
        raise RuntimeError("服务进程存在但健康检查失败，请先停止服务")
    clear_stale_socket()
    PID.unlink(missing_ok=True)
    child = subprocess.Popen(COMMAND, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 12
        while child.poll() is None and time.monotonic() < deadline:
            if healthy(child.pid):
                mark = identity(child.pid)
                if not mark:
                    break
                with PID.open("x") as record:
                    record.write(f"{child.pid} {mark}\n")
                return
            time.sleep(0.1)
        raise RuntimeError("HeyBox 未就绪，请核对 Python 依赖、目录权限和网关配置")
    except BaseException:
        child.terminate()
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        PID.unlink(missing_ok=True)
        clear_stale_socket()
        raise


def stop():
    pid = running()
    if pid:
        try:
            if sys.platform == "linux":
                # Re-check after opening the pidfd. A recycled PID must never be signalled.
                handle = os.pidfd_open(pid)
                try:
                    if running() == pid:
                        signal.pidfd_send_signal(handle, signal.SIGTERM)
                finally:
                    os.close(handle)
            elif running() == pid:
                os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 10
        while running():
            if time.monotonic() >= deadline:
                raise RuntimeError("服务未按时停止，请检查音频设备和模型连接")
            time.sleep(0.1)
    clear_stale_socket()
    PID.unlink(missing_ok=True)


def main(action):
    if action == "status":
        return 0 if healthy(running()) else 3
    fd = os.open(TMP / "heybox.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "start":
            start()
        elif action == "stop":
            stop()
        else:
            return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except (OSError, RuntimeError) as error:
        message = str(error) if isinstance(error, RuntimeError) else "操作失败，请检查目录权限或稍后重试"
        print(message, file=sys.stderr)
        if os.environ.get("TRIM_TEMP_LOGFILE"):
            with open(os.environ["TRIM_TEMP_LOGFILE"], "a", encoding="utf-8") as log:
                print(message, file=log)
        sys.exit(3 if sys.argv[1] == "status" else 1)
