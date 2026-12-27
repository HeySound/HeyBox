"""Build the independent helper offline and include its matching source."""
from pathlib import Path
import os
import subprocess
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


def build(root: Path, app: Path):
    bridge = root / "bridge"
    binary = app / "bin/heybox-music"
    archive = app / "notices/heybox-music-source.zip"
    binary.parent.mkdir(parents=True, exist_ok=True)
    archive.parent.mkdir(parents=True, exist_ok=True)
    if binary.exists() or archive.exists():
        raise ValueError("音桥构建目录非空")
    inputs = [root / "scripts/build_music.py", root / "heybox/builtin_music.py",
              root / "heybox/music.py", root / "heybox/music_check.py"]
    for file in sorted(bridge.rglob("*")):
        if file.is_symlink():
            raise ValueError("音桥源码不能包含符号链接")
        if file.is_dir():
            continue
        if file.name not in ("go.mod", "README.md", "THIRD_PARTY_NOTICES.md", "LICENSE") and file.suffix != ".go":
            raise ValueError(f"未知音桥文件 {file.name}")
        inputs.append(file)
    env = dict(os.environ, GOOS="linux", GOARCH="amd64", GOAMD64="v1", CGO_ENABLED="0",
               GOWORK="off", GOENV="off", GOTOOLCHAIN="local", GOTELEMETRY="off",
               GOPROXY="off", GOSUMDB="off", GOFLAGS="", GOEXPERIMENT="")
    go = Path(subprocess.check_output(["go", "env", "GOROOT"], env=env, text=True).strip())
    with ZipFile(archive, "x") as out:
        for path in inputs + [go / "LICENSE", go / "PATENTS"]:
            if path.is_symlink() or not path.is_file():
                raise ValueError("音桥源码或许可缺失")
            name = path.relative_to(root).as_posix() if path in inputs else "go/" + path.name
            info = ZipInfo(name)
            info.external_attr = 0o100644 << 16
            out.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
    subprocess.run(["go", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w -buildid=",
                    "-o", str(binary.resolve()), "./cmd/heybox-music"], env=env, cwd=bridge, check=True)
    with binary.open("rb") as stream:
        header = stream.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
        raise ValueError("内置音桥必须为 Linux x86_64 ELF")
    binary.chmod(0o755)
    return binary, archive


if __name__ == "__main__":
    build(Path(__file__).resolve().parents[1], Path(sys.argv[1]).resolve())
