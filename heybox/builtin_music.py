"""Single-request, private pipe to the bundled fnMusic client."""
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
from time import monotonic

from .music import Music, MusicError, MusicTimeout, _AUDIO_LIMIT, _JSON_LIMIT

HELPER = Path(__file__).resolve().parents[1] / "bin" / "heybox-music"
_FIELDS = {"status": set(), "unbind": set(), "certificate": {"port"},
           "bind": {"port", "spki", "username", "password", "accessCode"}}
_READ = {"ping", "search3", "getRandomSongs", "getStarred2", "getPlaylists", "getPlaylist", "stream"}
_ERRORS = {
    "音乐请求参数无效", "无法连接飞牛 HTTPS 网关，请检查端口", "网关证书无效或已变化，请重新核对指纹",
    "请检查飞牛设备访问码", "尝试过于频繁，请稍后再试", "飞牛音乐登录失败，请检查账号和密码",
    "无法读取飞牛音乐，请检查服务和曲库权限", "音乐授权已失效，请重新绑定", "搜索条件无效",
    "飞牛音乐返回的内容过大", "无法连接本机飞牛音乐，请检查应用和套接字权限", "请先绑定飞牛音乐",
    "无法读写音乐授权，请检查应用配置目录权限", "音乐授权不可用，请解绑后重新绑定",
    "音乐绑定正在更新，请稍后再试",
}
_BAD = "内置音桥未能完成请求"
_PIN = re.compile("[0-9a-f]{64}")


def _exchange(child, data, limit, deadline, cancel):
    # Never block on a full pipe or wait for an entire download after an interruption.
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdin, selectors.EVENT_WRITE)
        selector.register(child.stdout, selectors.EVENT_READ)
        while selector.get_map():
            if cancel is not None:
                cancel.check()
            if monotonic() >= deadline:
                raise TimeoutError
            for key, _ in selector.select(0.1):
                if key.fileobj is child.stdin:
                    sent = os.write(key.fd, data[:512])  # POSIX minimum PIPE_BUF
                    data = data[sent:]
                    if not data:
                        selector.unregister(child.stdin)
                        child.stdin.close()
                else:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(child.stdout)
                    elif len(output) + len(chunk) > limit:
                        raise MusicError("内置音桥返回的内容过大")
                    else:
                        output.extend(chunk)
    if cancel is not None:
        cancel.check()
    child.wait(timeout=max(0, deadline - monotonic()))
    return bytes(output)


def _call(op, args, cancel=None):
    data = json.dumps({"op": op, "args": args}, ensure_ascii=False).encode()
    if len(data) > 32768:
        raise MusicError("音乐请求参数过长")
    if cancel is not None:
        cancel.check()
    timeout = {"stream": 32, "bind": 22}.get(op, 10)
    try:
        with subprocess.Popen([str(HELPER)], env={"TRIM_PKGETC": os.environ["TRIM_PKGETC"]},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as child:
            try:
                result = _exchange(child, data, _AUDIO_LIMIT if op == "stream" else _JSON_LIMIT,
                                   monotonic() + timeout, cancel)
            finally:
                if child.poll() is None:
                    child.kill()
    except (subprocess.TimeoutExpired, TimeoutError):
        if op in _READ:
            raise MusicTimeout(op) from None
        raise MusicError("内置音桥请求超时") from None
    except (OSError, KeyError):
        raise MusicError("无法启动内置音桥，请检查应用安装与权限") from None
    if child.returncode:
        if len(result) <= 1024:
            try:
                message = json.loads(result)["error"]
                if message == "音乐读取超时" and op in _READ:
                    raise MusicTimeout(op)
                if message in _ERRORS:
                    raise MusicError(message)
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
        raise MusicError(_BAD)
    if not result or (op == "stream" and result[:64].lstrip().startswith((b"{", b"<"))):
        raise MusicError(_BAD)
    return result


def manage(op, args):
    if (op not in _FIELDS or not isinstance(args, dict) or args.keys() != _FIELDS[op]
            or any(not isinstance(v, str) or len(v) > 2048 or (v and not v.isprintable())
                   for v in args.values())):
        raise MusicError("音乐请求参数无效")
    if "port" in args and (not re.fullmatch("[1-9][0-9]{0,4}", args["port"]) or int(args["port"]) > 65535):
        raise MusicError("请填写飞牛 HTTPS 端口")
    if op == "bind" and (not _PIN.fullmatch(args["spki"]) or not args["username"].strip()
                         or not args["password"] or len(args["accessCode"]) > 1024):
        raise MusicError("请核对网关、指纹与账号")
    try:
        result = json.loads(_call(op, args))
        if op == "certificate" and _PIN.fullmatch(result["spki"]):
            return {"spki": result["spki"]}
        if op != "certificate" and type(result["bound"]) is bool:
            return {"bound": result["bound"]}
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise MusicError(_BAD)


class BuiltinMusic(Music):
    def __init__(self):
        pass  # No endpoint or reusable password in the voice process.

    def configured(self):
        root = os.environ.get("TRIM_PKGETC")
        return bool(root and (Path(root) / "music/session.enc").is_file())

    def _post(self, method, *, cancel=None, **params):
        if method not in _READ:
            raise MusicError("不支持的音乐操作")
        if not self.configured():
            raise MusicError("请先绑定飞牛音乐")
        return _call(method, {k: str(v) for k, v in params.items()}, cancel)
