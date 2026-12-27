"""Fetch corresponding library sources for a Linux x86-64 HeyBox release."""
import argparse
import hashlib
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

CENTOS = "https://vault.centos.org/7.9.2009/os/Source/SPackages/"
SOURCES = {
    "alsa-lib-1.2.12.tar.gz": (
        "https://codeload.github.com/alsa-project/alsa-lib/tar.gz/refs/tags/v1.2.12",
        860668, "f067dbba9376e5bbbb417b77751d2a9f2f277c54fb3a2b5c023cc2c7dfb4e3c1"),
    "gcc-4.8.5-44.el7.src.rpm": (
        CENTOS + "gcc-4.8.5-44.el7.src.rpm",
        79314655, "642c4085f6af9565e39583e54a9d7a5d9e6b93dd8c8e9474aec8a892d6c7aa36"),
    "gcc-libraries-8.3.1-2.1.1.el7.src.rpm": (
        CENTOS + "gcc-libraries-8.3.1-2.1.1.el7.src.rpm",
        137336608, "cf2a1d2c2e5a56eb2e495c2638e64769b73db07555e1f7ce34cbd9feff6891f5"),
}


def verify(path: Path, size: int, expected: str):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError(f"缺少源包或大小异常 {path.name}")
    with path.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != expected:
            raise ValueError(f"源包 SHA-256 校验失败 {path.name}")


def download(url: str, size: int, dest):
    # Request bounded ranges for the large SRPMs. A server may send the whole file.
    while dest.tell() < size:
        start = dest.tell()
        end = min(start + 4 * 1024 * 1024, size) - 1
        req = Request(url, headers={"Range": f"bytes={start}-{end}"})
        for attempt in range(3):
            try:
                with urlopen(req, timeout=45) as src:
                    if src.status == 200 and start == 0:
                        remaining = size
                    elif (src.status == 206 and
                          src.headers.get("Content-Range") == f"bytes {start}-{end}/{size}"):
                        remaining = end - start + 1
                    else:
                        raise ValueError("源包响应范围错误")
                    while remaining:
                        data = src.read(min(1024 * 1024, remaining))
                        if not data:
                            raise OSError("源包传输中断")
                        dest.write(data)
                        remaining -= len(data)
                    if src.read(1):
                        raise ValueError("源包响应超出预期大小")
                break
            except (OSError, HTTPException):
                if attempt == 2:
                    raise
                dest.seek(start)
                dest.truncate()


def main():
    parser = argparse.ArgumentParser(description="准备与 HeyBox 安装包一并提供的库源码")
    parser.add_argument("--output", required=True, type=Path, help="源包目录")
    parser.add_argument("--verify", action="store_true", help="仅离线核验现有文件")
    args = parser.parse_args()
    if not args.verify:
        args.output.mkdir(parents=True, exist_ok=True)
    for name, (url, size, expected) in SOURCES.items():
        target = args.output / name
        if args.verify or target.exists() or target.is_symlink():
            verify(target, size, expected)
        else:
            with NamedTemporaryFile(dir=args.output) as tmp:
                download(url, size, tmp)
                tmp.flush()
                verify(Path(tmp.name), size, expected)
                # Publish only verified data, never overwrite an existing file.
                target.hardlink_to(tmp.name)
        print(f"{expected}  {name}")


if __name__ == "__main__":
    try:
        main()
    except (HTTPException, OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
