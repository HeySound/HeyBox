"""Build a per-site Windows x64 launcher directory. Nothing runs on the PC here."""

import argparse
import hashlib
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

SOURCE = Path(__file__).resolve().parent
GATEWAY = "heybox-gateway.exe"
SCRIPTS = ("HeyBox-Lan.ps1", "HeyBox-LocalAI.ps1", "HeyBox-Ollama.ps1")


def private_ip(value):
    address = IPv4Address(value)
    if not any(address in IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Expected a private IPv4 address")
    return str(address)


def launcher(folder, action, windows, nas):
    start = action == "Lan"
    script = SCRIPTS[1] if start else SCRIPTS[0]
    files = (*SCRIPTS, GATEWAY) if start else (SCRIPTS[0],)
    ps = (
        "$ErrorActionPreference='Stop'; "
        "if ((Get-ExecutionPolicy) -ne 'RemoteSigned' -or "
        "(Get-ExecutionPolicy -Scope CurrentUser) -eq 'AllSigned' -or "
        "(Get-ExecutionPolicy -Scope LocalMachine) -eq 'AllSigned') "
        "{ throw 'PowerShell policy requires review.' }; "
    )
    for name in files:
        digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        ps += (
            f"if ((Get-FileHash -LiteralPath (Join-Path $env:HB_HOME '{name}') "
            f"-Algorithm SHA256).Hash -ne '{digest}') {{ throw 'Unexpected file {name}' }}; "
        )
    ps += f"& (Join-Path $env:HB_HOME '{script}') -Action {action} -WindowsIP '{windows}' -NasIP '{nas}'"
    instruction = ("Use a regular account. Keep this window open. Press Ctrl+C to stop."
                   if start else f"Run as administrator to {action.lower()} the HeyBox firewall rule only.")
    text = rf"""@echo off
setlocal EnableExtensions DisableDelayedExpansion
title HeyBox - {action}
echo NAS {nas} to this PC {windows} TCP 11435, private network only.
echo {instruction}
echo RemoteSigned applies to this process only.
set "HB_HOME=%~dp0."
cd /d "%SystemRoot%\System32" || exit /b 1
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -Command "{ps}"
if errorlevel 1 (
  echo HeyBox stopped. Keep the message above for review.
  pause
  exit /b 1
)
echo Finished.
pause
"""
    return text.replace("\n", "\r\n").encode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", required=True, type=private_ip)
    parser.add_argument("--nas", required=True, type=private_ip)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    target = args.output.resolve()
    if args.nas == args.windows or target.exists() or target.is_relative_to(SOURCE.parents[1]):
        parser.error("Use distinct private IPs and a new directory outside this repository")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "HeyBox-LAN"
        stage.mkdir()
        for script in SCRIPTS:
            shutil.copyfile(SOURCE / script, stage / script)
            if not (stage / script).read_bytes().startswith(b"\xef\xbb\xbf"):
                raise ValueError(f"{script} must use UTF-8 with BOM for PowerShell 5.1")
        subprocess.run(
            ["go", "build", "-buildvcs=false", "-trimpath", "-ldflags=-s -w", "-o", str(stage / GATEWAY), "."],
            cwd=SOURCE / "gateway", check=True,
            env=dict(os.environ, CGO_ENABLED="0", GOOS="windows", GOARCH="amd64", GOTOOLCHAIN="local"),
        )
        for name, action in (("1-Install-Rule", "Install"), ("2-Start", "Lan"), ("Remove-Rule", "Remove")):
            (stage / f"{name}.cmd").write_bytes(launcher(stage, action, args.windows, args.nas))
        stage.rename(target)
    print(f"Created {target.name} for Windows x64. Keep all files together.")


if __name__ == "__main__":
    main()
