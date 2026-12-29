"""Read-only fnOS / GitHub consistency checks. No login or publishing.

Run without arguments to check the current sources. To compare the public
release, supply the version from fnOS history (not a test device) and pipe
the public GitHub releases/latest response into --github-json -.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
RELEASES = "https://github.com/HeySound/HeyBox/releases/tag/v"
OFFICIAL = "https://fnnas.com/"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def requirements(text):
    """Return the documented minimum fnOS and Python versions, including patch number."""
    os_version = re.search(r"\bfnOS\s+([0-9]+\.[0-9]+\.[0-9]+)\b", text)
    python = re.search(r"\bPython\s+([0-9]+)\.([0-9]+)\b", text)
    require("x86_64" in text and os_version and python, "缺少 x86_64、最低 fnOS 或 Python 版本")
    return os_version[1], "".join(python.groups())


def sources(root):
    manifest = (root / "fnos/manifest").read_text(encoding="utf-8")
    versions = re.findall(r"^version=(.*)$", manifest, re.M)
    require(len(versions) == 1 and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", versions[0]),
            "飞牛清单版本无效")
    version = versions[0]
    for item in ("appname=heybox", "display_name=HeyBox", "maintainer=HeySound"):
        require(item in manifest.splitlines(), "飞牛清单缺少 " + item)
    page = (root / "heybox/index.html").read_text(encoding="utf-8")
    require(f">HeyBox {version}<" in page, "面板页脚与清单版本不同")
    guide = (root / "docs/local-build.md").read_text(encoding="utf-8")
    require(f"project=HeyBox-{version}-x86_64-fnpack-project" in guide.splitlines(),
            "打包示例与清单版本不同")
    notes = root / f"docs/release-{version}.md"
    readme = (root / "README.md").read_text(encoding="utf-8")
    require(f"docs/{notes.name}" in readme and OFFICIAL in readme, "README 缺少当前版本说明或飞牛官网")
    os_version, python = requirements(notes.read_text(encoding="utf-8"))
    for item in ("platform=x86", f"os_min_version={os_version}", f"install_dep_apps=python{python}"):
        require(item in manifest.splitlines(), "发行说明与飞牛清单的安装要求不同 " + item)
    for path in (root / "README.md", notes, root / "docs/interface.md"):
        content = path.read_text(encoding="utf-8")
        images = re.findall(r'(?<=[("])([^"()\s]*panel[-a-z]*\.png)(?=[")])', content)
        require(images, f"{path.name} 没有面板截图")
        for name in images:
            img = (path.parent / unquote(name)).resolve()
            require(img.parent == (root / "docs" / version).resolve() and img.is_file(),
                    f"{path.name} 的截图缺失或版本不符 {name}")
    return version, readme


def check_digests(body, assets, project):
    """Compare API digests with all rows in the Markdown SHA256SUMS block."""
    uploaded = {}
    for item in assets:
        require(isinstance(item, dict) and isinstance(item.get("name"), str)
                and item["name"] and item["name"] not in uploaded and item.get("state") == "uploaded"
                and type(item.get("size")) is int and item["size"] > 0, "GitHub 附件不完整或重名")
        uploaded[item["name"]] = item.get("digest")
    # GitHub normalizes line endings in Markdown. Our release script writes
    # the checksums attachment with LF, including a final newline.
    rows = [line for line in body.splitlines() if re.fullmatch(r"[0-9a-f]{64}  [^\s/\\]+", line)]
    entries = {line[66:]: "sha256:" + line[:64] for line in rows}
    require(project in entries and len(entries) == len(rows) and "SHA256SUMS" not in entries,
            "发行说明缺少工程摘要或有重复条目")
    checksums = ("\n".join(rows) + "\n").encode("utf-8")
    entries["SHA256SUMS"] = "sha256:" + hashlib.sha256(checksums).hexdigest()
    require(entries == uploaded, "发行说明、SHA256SUMS 和 GitHub 附件列表或摘要不一致")


def published(store_version, readme, github):
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", store_version), "请填写飞牛已上线的版本号")
    require(github.get("draft") is False and github.get("prerelease") is False,
            "GitHub 返回的不是正式发行版")
    url = RELEASES + store_version
    require(github.get("tag_name") == "v" + store_version and github.get("html_url") == url,
            "GitHub 正式版与飞牛已上线版本不同")
    require(url + ")" in readme and isinstance(github.get("body"), str) and OFFICIAL in github["body"],
            "请核对 README 正式版链接和 GitHub 发行说明中的飞牛官网")
    # The preview branch may target a different minimum OS. Compare its
    # *stable installation paragraph*, not the preview manifest, to Latest.
    stable = [s for s in readme.splitlines() if s.startswith("**正式版 ")]
    require(len(stable) == 1 and stable[0].startswith(f"**正式版 {store_version}**")
            and requirements(stable[0]) == requirements(github["body"]), "正式版安装说明与 GitHub 不同")
    assets = github.get("assets")
    require(isinstance(assets, list), "GitHub 附件清单格式错误")
    check_digests(github["body"], assets, f"HeyBox-{store_version}-x86_64-fnpack-project.tar.gz")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--store-version", help="开发者中心历史版本中已上线的版本")
    cli.add_argument("--github-json", type=argparse.FileType("r", encoding="utf-8"),
                     help="GitHub releases/latest 的 JSON 文件，- 表示标准输入")
    args = cli.parse_args()
    if bool(args.store_version) != bool(args.github_json):
        cli.error("核对正式版时请同时提供 --store-version 和 --github-json")
    try:
        version, readme = sources(ROOT)
        print(f"本地 {version} 清单、面板、打包示例与截图引用一致")
        if args.github_json:
            data = json.load(args.github_json)
            require(isinstance(data, dict), "GitHub 发行信息格式错误")
            published(args.store_version, readme, data)
            print(f"飞牛已上线版本与 GitHub 正式版均为 {args.store_version}，安装要求与 {len(data['assets'])} 项附件摘要一致")
    except (OSError, ValueError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    main()
