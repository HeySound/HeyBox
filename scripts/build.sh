#!/bin/sh
# Build only. No NAS access, credentials, signing or application startup.
set -eu
umask 022
case "${KWS_ARCHIVE:-}" in
    ""|/*) ;;
    *) export KWS_ARCHIVE="$PWD/$KWS_ARCHIVE" ;;
esac
case "${ASR_ARCHIVE:-}" in
    ""|/*) ;;
    *) export ASR_ARCHIVE="$PWD/$ASR_ARCHIVE" ;;
esac
case "${TTS_ARCHIVE:-}" in
    ""|/*) ;;
    *) export TTS_ARCHIVE="$PWD/$TTS_ARCHIVE" ;;
esac
case "${MILI_MODELS:-}" in
    ""|/*) ;;
    *) export MILI_MODELS="$PWD/$MILI_MODELS" ;;
esac
cd "$(dirname "$0")/.."
for tool in python3 uv fnpack go cargo rustc; do
    command -v "$tool" >/dev/null || { echo "缺少 $tool" >&2; exit 1; }
done
if [ -L dist ] || [ -L dist/package ]; then
    echo "构建目录不能是符号链接" >&2
    exit 1
fi
mkdir -p dist
stage=$(mktemp -d dist/.build.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT
pkg="$stage/package"
app="$pkg/app"
vendor="$app/vendor"
mkdir -p "$app"
python3 -I -B scripts/build_music.py "$app"
python3 -I -B scripts/build_voice.py "$app"
python3 -I -B scripts/prepare_model.py --output "$app/models"
UV_COMPILE_BYTECODE=0 uv pip install --target "$vendor" --python-version 3.12 \
    --python-platform x86_64-manylinux_2_28 --only-binary :all: --require-hashes \
    --link-mode copy --no-python-downloads -r requirements-linux.lock

python3 -I -B - "$pkg" <<'PY'
from pathlib import Path
import shutil
import sys

pkg = Path(sys.argv[1])
vendor = pkg / "app/vendor"
# uv's command wrappers embed the build host's interpreter path. We only import the libraries.
shutil.rmtree(vendor / "bin")
(vendor / ".lock").unlink(missing_ok=True)
for record in vendor.glob("*.dist-info/RECORD"):
    lines = record.read_text().splitlines(keepends=True)
    record.write_text("".join(line for line in lines if not line.startswith("bin/")))

assets = {".py", ".html", ".css", ".js", ".txt", ".png", ".svg"}
package_files = {
    "manifest", "config/privilege", "config/resource", "app/ui/config",
    "cmd/main", "wizard/install", "wizard/uninstall", "wizard/upgrade", "wizard/config",
    *(f"cmd/{op}_{stage}" for op in ("install", "upgrade", "config", "uninstall")
      for stage in ("init", "callback")),
}
for root, dest in [(Path("fnos"), pkg), (Path("heybox"), pkg / "app/heybox"),
                   (Path("docs/notices"), pkg / "app/notices")]:
    if root.is_symlink() or not root.is_dir():
        raise SystemExit(f"无效源码目录 {root}")
    for src in sorted(root.rglob("*")):
        rel = src.relative_to(root)
        if any(p.startswith(".") or p == "__pycache__" for p in rel.parts):
            continue
        if src.is_symlink():
            raise SystemExit(f"拒绝打包符号链接 {src}")
        if not src.is_file():
            continue
        if src.suffix.lower() not in assets and not (dest == pkg and str(rel) in package_files):
            raise SystemExit(f"未列入打包清单 {src}")
        out = dest / rel
        out.parent.mkdir(exist_ok=True, parents=True)
        if out.exists():
            raise SystemExit(f"文件冲突 {src}")
        shutil.copyfile(src, out)
        out.chmod(0o755 if src.parent == Path("fnos/cmd") else 0o644)

shutil.copyfile("docs/dependencies.md", pkg / "app/DEPENDENCIES.md")
if not (pkg / "app/heybox/__init__.py").is_file():
    raise SystemExit("缺少 HeyBox 模块")
for entry in pkg.rglob("*"):
    if (entry.is_symlink() or entry.name in {"__pycache__", "direct_url.json", ".env", ".DS_Store"}
            or entry.suffix.lower() in {".pyc", ".pyo", ".env", ".key", ".pem", ".crt", ".wav", ".mp3"}):
        raise SystemExit(f"拒绝打包 {entry}")
    if entry.suffix == ".so" or ".so." in entry.name:
        with entry.open("rb") as lib:
            header = lib.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
            raise SystemExit(f"动态库不是 Linux x86_64 ELF 文件 {entry}")
PY

version=$(sed -n 's/^version=//p' "$pkg/manifest")
case "$version" in ""|*[!0-9A-Za-z.-]*) echo "版本号错误" >&2; exit 1 ;; esac
grep -qx 'appname=heybox' "$pkg/manifest"
grep -qx 'platform=x86' "$pkg/manifest"
(cd "$pkg" && fnpack build --nosign)
set -- "$pkg"/heybox*.fpk
[ "$#" -eq 1 ] && [ -s "$1" ] || { echo "未找到唯一的开发包" >&2; exit 1; }
output="dist/heybox-$version-x86-dev.fpk"
mv "$1" "$stage/debug.fpk"
if [ -e dist/package ]; then
    grep -qx 'appname=heybox' dist/package/manifest || exit 1
    mv dist/package "$stage/previous-package"
fi
mv "$pkg" dist/package
mv "$stage/debug.fpk" "$output"
printf '未签名调试包 %s\n' "$output"
