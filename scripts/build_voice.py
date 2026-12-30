"""Build the offline 24 kHz worker. No target-side downloads or user data."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import zipfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-unknown-linux-musl"
REV = "5e3e9c79d4d21f04d1265e3c804919a327c05246"
WEIGHTS = {
    "mili-tts-zh/mili-tts-zh-luchuan-q8_0.gguf":
        (5054720, "52a472d3fd8bb9e5ace8933175054f165fe993551ee9b67573cf2f334b129ddc"),
    "mili-yomi-zh/mili-yomi-zh-q8_0.gguf":
        (3003648, "fb2c694ef77499d2764ba3dc23f904cedc418f1d611543b41b36e54754bfa476"),
}
SOURCES = ("Cargo.toml", "Cargo.lock", "src/main.rs", "src/reading.rs")


def weights(output: Path):
    local = os.environ.get("MILI_MODELS")
    for name, (size, expected) in WEIGHTS.items():
        dest = output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://huggingface.co/kevinzhow/mili-tts/resolve/{REV}/{name}"
        with (open(Path(local) / name, "rb") if local else urlopen(url, timeout=120)) as src:
            data = src.read(size + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"陆川模型大小或 SHA-256 不符 {name}")
        with dest.open("xb") as out:
            out.write(data)


def build(app: Path):
    crate = ROOT / "native/mili"
    binary = app / "bin/heybox-mili"
    archive = app / "notices/heybox-mili-source.zip"
    for path in (binary, archive):
        if path.exists() or path.is_symlink():
            raise ValueError("合成程序构建目录非空")
        path.parent.mkdir(parents=True, exist_ok=True)
    sysroot = Path(subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip())
    with zipfile.ZipFile(archive, "x") as out:
        info = zipfile.ZipInfo("rust/COPYRIGHT-library.html")
        info.external_attr = 0o100644 << 16
        out.writestr(info, (sysroot / "share/doc/rust/COPYRIGHT-library.html").read_bytes(),
                     compress_type=zipfile.ZIP_DEFLATED)
        for path in [ROOT / "scripts/build_voice.py", *(crate / name for name in SOURCES)]:
            if not path.is_file() or path.is_symlink():
                raise ValueError("缺少合成程序源码或路径无效")
            info = zipfile.ZipInfo(path.relative_to(ROOT).as_posix())
            info.external_attr = 0o100644 << 16
            out.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)

    # Paths in panic strings may contain local usernames even in stripped release builds.
    # The encoded form also preserves whitespace in CARGO_HOME and workspace paths.
    cache = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
    target = Path(os.environ.get("CARGO_TARGET_DIR", crate / "target")).resolve()
    flags = [f"--remap-path-prefix={path}={label}" for path, label in (
        (cache, "/cargo"), (target, "/target"), (ROOT, "/heybox"), (Path.home(), "/home-build"))]
    env = dict(os.environ, CARGO_HOME=str(cache), CARGO_TARGET_DIR=str(target),
               CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags))
    env.setdefault("CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER", "rust-lld")
    subprocess.run(["cargo", "build", "--locked", "--release", "--target", TARGET], cwd=crate,
                   env=env, check=True)
    source = target / TARGET / "release/heybox-mili"
    data = source.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01" or data[18:20] != b"\x3e\x00":
        raise ValueError("合成程序必须为 Linux x86_64 ELF")
    if any(token in data for token in (b"/Users/", b"/home/", b"\\Users\\", os.fsencode(ROOT))):
        raise ValueError("合成程序残留本机路径")
    shutil.copyfile(source, binary)
    binary.chmod(0o755)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--code-only", action="store_true", help="Skip weights when verifying an existing tree")
    args = parser.parse_args()
    build(args.app.resolve())
    if not args.code_only:
        weights(args.app / "models/mili")
