import json
import os
from queue import SimpleQueue
import sys


def report(state, detail=""):
    message = {"turn": detail} if state == "本轮统计" else {"state": state, "detail": detail}
    print(json.dumps(message), flush=True)


def applied(success):
    print(json.dumps({"applied": success}), flush=True)


def watch_parent(requests):
    # Keep EOF independent of model/driver calls, even while applying new settings.
    try:
        with os.fdopen(0, "rb", buffering=0, closefd=False) as pipe:
            for line in pipe:
                if line == b"reload\n":
                    requests.put(applied)
    finally:
        os._exit(0)


def listen():
    import threading

    requests = SimpleQueue()
    threading.Thread(target=watch_parent, args=(requests,), daemon=True).start()
    try:
        from . import settings
        from .audio import AudioError, ma
        from .assistant import run
    except (ImportError, OSError):
        report("未启动", "音频运行库不可用，请检查架构和 Python 版本")
        return 1
    try:
        run(settings.load(), report, requests)
    except AudioError as error:
        report("未启动", str(error))
    except ma.MiniaudioError:
        report("未启动", "无法打开音频设备，请检查连接、权限及声卡占用")
    except Exception:
        report("未启动", "音频服务启动失败，请检查唤醒模型、设备和配置")
    return 1


def test_wake(filename, word):
    import wave
    from .audio import AudioError, Wake, FRAME, RATE
    try:
        wake = Wake(word)
    except AudioError as error:
        raise SystemExit(str(error)) from None
    with wave.open(filename, "rb") as f:
        if (f.getframerate(), f.getnchannels(), f.getsampwidth()) != (RATE, 1, 2):
            raise SystemExit("请提供单声道 16 kHz PCM16 WAV 文件")
        while data := f.readframes(FRAME):
            if wake.feed(data):
                print(f"{wake.matched}  {f.tell() / RATE:.2f} s")
                return 0
        for _ in range(40):
            if wake.feed(bytes(FRAME * 2)):
                print(wake.matched)
                return 0
    print("未唤醒")
    return 1


def main():
    args = sys.argv[1:]
    if args == ["serve"]:
        from .server import serve
        serve()
    elif args == ["listen"]:
        return listen()
    elif args == ["devices"]:
        from .devices import devices
        print(json.dumps({k: list(v) for k, v in devices().items()}))
    elif len(args) in (2, 3) and args[0] == "wake-test":
        from .settings import WORDS
        return test_wake(args[1], args[2] if len(args) == 3 else WORDS)
    else:
        raise SystemExit("python -m heybox serve | devices | wake-test FILE [WORD]")


if __name__ == "__main__":
    sys.exit(main())
