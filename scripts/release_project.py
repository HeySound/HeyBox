"""Create a reproducible HeyBox fnpack project from a verified dist/package."""
import gzip
import hashlib
import io
from pathlib import Path
import re
import tarfile
import tempfile
import subprocess
import sys


# Paths relative to the fnpack project. Do not publish arbitrary workspace files.
FILES = {
    "": ("fnos", """
        ICON.PNG ICON_256.PNG manifest config/privilege config/resource wizard/install
        app/lifecycle.py app/ui/config app/ui/images/icon_256.png app/ui/images/icon_64.png
        cmd/main cmd/config_callback cmd/config_init cmd/install_callback cmd/install_init
        cmd/uninstall_callback cmd/uninstall_init cmd/upgrade_callback cmd/upgrade_init
    """),
    "app/heybox": ("heybox", """
        LICENSE.ios27.txt __init__.py __main__.py agent.py app.css app.js assistant.py
        audio.py builtin_music.py cities.txt commands.txt devices.py duplex.py echo.py harness.py
        hermes-satellite-LICENSE.txt index.html keywords.txt local.py mic_check.py mili.py mixer.py models.py music.py
        music_check.py network.py online_asr.py probe.py server.py settings.py skills.py speech_text.py
        stream_remote.py timers.py turns.py volume.py wakewords.py weather.py
    """),
    "app/notices": ("docs/notices", """
        LGPL-2.1.txt README.txt kaldi-LICENSE.txt libffi-LICENSE.txt onnxruntime-LICENSE.txt
        onnxruntime-ThirdPartyNotices.txt pywebrtc-components.txt sherpa-onnx-components.txt
    """),
    "app/notices/mili": ("docs/notices/mili", """
        CREDITS.txt OpenCC-LICENSE.txt adler2-LICENSE-MIT.txt
        bytecount-LICENSE.MIT.txt chibi-LICENSE.txt chibi-NOTICE.txt
        itoa-LICENSE-MIT.txt jieba-LICENSE.txt jieba-rs-LICENSE.txt
        memchr-LICENSE-MIT.txt mili-tts-LICENSE.txt mili-tts-NOTICE.txt
        miniz_oxide-LICENSE-MIT.md.txt musl-COPYRIGHT.txt phrase-pinyin-data-LICENSE.txt
        pinyin-data-LICENSE.txt proc-macro2-LICENSE-MIT.txt quote-LICENSE-MIT.txt
        rustc-hash-LICENSE-MIT.txt serde-LICENSE-MIT.txt serde_core-LICENSE-MIT.txt
        serde_derive-LICENSE-MIT.txt serde_json-LICENSE-MIT.txt syn-LICENSE-MIT.txt
        tinyvec-LICENSE-MIT.md.txt unicode-ident-LICENSE-MIT.txt unicode-ident-LICENSE-UNICODE.txt
        unicode-normalization-LICENSE-MIT.txt unicode-normalization-LICENSE-UNICODE.txt weights-LICENSE.txt
        weights-NOTICE.txt zmij-LICENSE-MIT.txt
    """),
}
# SHA-256 of sorted "<sha256>  app/...<LF>" entries. Recheck on dependency
# changes, including the uv version. This also covers the wheel RECORD files.
PINS = {
    "app/models": "ba0bcd76c442d62892b4d2fbf7f2931e571903e928e8619fb91dc570a5039486",
    "app/vendor": "fb5b41af8790e3c52f181048877a688b54515fb3fa90938a17e69f6fb97db281",
}
PRIVATE = re.compile(
    rb"(?i)(?:/Users/|/home/|[a-z]:[\\/]Users[\\/])[^/\\\s]+[/\\]"
    rb"|-----BEGIN [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)-----"
    rb"|https?://[^\s/:@]+:[^\s/@]+@|\b(?:sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{16,}"
    rb"|(?:api[_-]?key|password|access[_-]?token)[\"']?\s*[:=]\s*[\"'][^\"'\r\n]{6,}[\"']"
)


def checked(path: Path, root: Path) -> bytes:
    if (path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1
            or path.stat().st_size > 128 * 1024 * 1024):
        raise ValueError(f"无效文件、链接或文件过大 {path.relative_to(root)}")
    return path.read_bytes()


def files(folder: Path):
    if folder.resolve() != folder or not folder.is_dir():
        raise ValueError("工程目录无效或含符号链接")
    children = list(folder.iterdir())
    if not children:
        raise ValueError(f"工程包含空目录 {folder.name}")
    for child in children:
        if child.is_symlink():
            raise ValueError("工程包含符号链接")
        if child.is_dir():
            yield from files(child)
        elif child.is_file():
            yield child
        else:
            raise ValueError("工程包含特殊文件")


def helper_digests(root):
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, "-I", "-B", str(root / "scripts/build_music.py"), tmp], check=True)
        subprocess.run([sys.executable, "-I", "-B", str(root / "scripts/build_voice.py"), tmp,
                        "--code-only"], check=True)
        return {"app/" + name: hashlib.sha256((Path(tmp) / name).read_bytes()).hexdigest()
                for name in ("bin/heybox-music", "notices/heybox-music-source.zip",
                             "bin/heybox-mili", "notices/heybox-mili-source.zip")}


def inventory(root: Path):
    package = root / "dist/package"
    sources = {"app/DEPENDENCIES.md": root / "docs/dependencies.md"}
    for prefix, (source, names) in FILES.items():
        for name in names.split():
            sources[(Path(prefix) / name).as_posix()] = root / source / name
    readme = root / "docs/local-build.md"
    data = checked(readme, root)
    if not data.strip() or PRIVATE.search(data):
        raise ValueError("构建说明为空或疑似含个人信息或凭据")
    members = {"README.md": (readme, hashlib.sha256(data).hexdigest())}
    trees = {key: hashlib.sha256() for key in PINS}
    generated = helper_digests(root)
    for name in sorted(f.relative_to(package).as_posix() for f in files(package)):
        key = "/".join(name.split("/")[:2])
        if key not in trees and name not in sources and name not in generated:
            raise ValueError(f"不在发布清单中 {name}")
        path = package / name
        data = checked(path, root)
        digest = hashlib.sha256(data).hexdigest()
        if name in generated:
            if digest != generated.pop(name) or PRIVATE.search(data):
                raise ValueError(f"本机组件包含私有信息或与源码构建结果不一致 {name}")
        elif key in trees:
            trees[key].update(f"{digest}  {name}\n".encode())
        else:
            if data != checked(sources.pop(name), root):
                raise ValueError(f"与当前源码不一致，请重新构建 {name}")
            if PRIVATE.search(data):
                raise ValueError(f"疑似含个人信息或凭据 {name}")
        members[f"heybox/{name}"] = path, digest
    if generated:
        raise ValueError(f"工程缺少文件 {min(generated)}")
    if sources:
        raise ValueError(f"工程缺少文件 {min(sources)}")
    for key, tree in trees.items():
        if tree.hexdigest() != PINS[key]:
            raise ValueError(f"{key} 文件清单或内容与已核验版本不符")
    manifest = checked(package / "manifest", root).decode("utf-8")
    fields = {}
    for field, pattern in (("appname", "heybox"), ("platform", "x86"), ("version", r"\d+\.\d+\.\d+")):
        values = re.findall(rf"^{field}=(.*)$", manifest, re.MULTILINE)
        if len(values) != 1 or not re.fullmatch(pattern, values[0], re.ASCII):
            raise ValueError(f"manifest 字段错误 {field}")
        fields[field] = values[0]
    return fields["version"], members


def write_project(stream, root, title, members):
    # Construct headers directly. Never copy host timestamps, uid/gid, ACLs or xattrs.
    checksums = "".join(f"{sha}  {name}\n" for name, (_, sha) in sorted(members.items()))
    directories = {parent for name in members for parent in Path(name).parents}
    with gzip.GzipFile(fileobj=stream, filename="", mode="wb", mtime=0, compresslevel=6) as gz, \
            tarfile.open(fileobj=gz, mode="w|", format=tarfile.USTAR_FORMAT) as tar:
        for directory in sorted(directories):
            info = tarfile.TarInfo(str(Path(title) / directory))
            info.type, info.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(info)
        for name in sorted([*members, "SHA256SUMS"]):
            if name == "SHA256SUMS":
                data = checksums.encode()
            else:
                path, sha = members[name]
                data = checked(path, root)
                if hashlib.sha256(data).hexdigest() != sha:
                    raise ValueError(f"生成期间文件发生变化 {name}")
            info = tarfile.TarInfo(f"{title}/{name}")
            info.mode = 0o755 if name.startswith(("heybox/cmd/", "heybox/app/bin/")) else 0o644
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def release(root: Path) -> Path:
    root = root.resolve()
    version, members = inventory(root)
    title = f"HeyBox-{version}-x86_64-fnpack-project"
    target = root / "dist" / f"{title}.tar.gz"
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError("输出路径无效或为符号链接")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        archive = Path(tmp) / target.name
        with archive.open("xb") as out:
            write_project(out, root, title, members)
        archive.replace(target)
    return target


if __name__ == "__main__":
    try:
        path = release(Path(__file__).resolve().parents[1])
        print(f"dist/{path.name}")
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"发布工程生成失败 {exc}") from exc
