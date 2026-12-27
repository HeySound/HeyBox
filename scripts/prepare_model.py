#!/usr/bin/env python3
"""Pin and extract the CPU models used by HeyBox. No downloads on the NAS."""

import argparse
import hashlib
import os
from pathlib import Path
import tarfile
import tempfile
from urllib.request import urlopen

RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


def transducer(suffix):
    return {
        **{f"{part}-{suffix}.int8.onnx": f"{part}.onnx"
           for part in ("encoder", "decoder", "joiner")},
        "tokens.txt": "tokens.txt", "README.md": "README.md"
    }


MODELS = {
    "kws": ("sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
            "b2f7c89690dc8ce4c6ed6afeab7cd800c36ad1421fb6b6302b4a4b194cf7f35f",
            transducer("epoch-12-avg-2-chunk-16-left-64")),
    "asr": ("sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23",
            "2cbd71b640d9c37d3784f29367333a4577b0398b62e9deeed418170b081cba8b",
            transducer("epoch-99-avg-1")),
    "tts": ("vits-icefall-zh-aishell3",
            "ab468db3a3308cdd861495e0db2f25d79418a0c00639f74944c7cdf5dd8c6ec1",
            {name: name for name in ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst",
                                      "date.fst", "number.fst", "speakers.txt")}),
}


def prepare(output: Path, kind: str):
    model, expected, files = MODELS[kind]
    archive = os.environ.get(f"{kind.upper()}_ARCHIVE")
    url = f"{RELEASE}/{kind}-models/{model}.tar.bz2"
    if output.is_symlink() or (output / kind).is_symlink():
        raise SystemExit("模型目标目录不能是符号链接")
    output.mkdir(parents=True, exist_ok=True)
    output = output / kind
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        payload = Path(tmp) / "weights.tar.bz2"
        with (Path(archive).open("rb") if archive else urlopen(url, timeout=120)) as source:
            with payload.open("wb") as dest:
                while chunk := source.read(1 << 20):
                    dest.write(chunk)
                    if dest.tell() > 100 << 20:
                        raise SystemExit("模型包过大")
        with payload.open("rb") as data:
            if hashlib.file_digest(data, "sha256").hexdigest() != expected:
                raise SystemExit(f"{model} SHA-256 不符，已停止")
        # Do not extract archive paths, links, test audio, or example scripts.
        wanted = {f"{model}/{src}": dst for src, dst in files.items()}
        with tarfile.open(payload, mode="r|bz2") as tar:
            for member in tar:
                name = wanted.pop(member.name, None)
                if name is None:
                    continue
                if not member.isfile():
                    raise SystemExit("模型包条目类型错误")
                with tar.extractfile(member) as data:
                    (Path(tmp) / name).write_bytes(data.read())
                if not wanted:
                    break
        if wanted:
            raise SystemExit(f"{model} 缺少文件")
        output.mkdir(exist_ok=True)
        for name in files.values():
            (Path(tmp) / name).replace(output / name)
    print(f"已验证并提取 {model} 到 {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "models")
    args = parser.parse_args()
    for name in MODELS:
        prepare(args.output, name)
