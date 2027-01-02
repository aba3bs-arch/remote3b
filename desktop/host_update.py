"""Let the store host keep itself running and update itself from the panel."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import host_install

TASK_NAME = "AM-CONNECT Host"
MAX_DOWNLOAD = 200_000_000
_mutex_handle = None


def state_dir() -> Path:
    configured = os.environ.get("LOCALAPPDATA")
    base = Path(configured) if configured else Path.home() / "AppData" / "Local"
    return base / "AM-CONNECT" / "agent"


def log(text: str) -> None:
    try:
        with (state_dir().parent / "agent.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text.rstrip()}\n")
    except OSError:
        pass


def read_env(folder: Path | None = None) -> dict:
    path = (folder or state_dir()) / ".env"
    values: dict = {}
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    except OSError:
        pass
    return values


def claim_single_instance() -> bool:
    """False when another host is already running on this PC."""
    global _mutex_handle
    if os.name != "nt":
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, "Local\\AM-CONNECT-Host")
    if not handle or kernel32.GetLastError() == 183:
        return False
    _mutex_handle = handle
    return True


def _powershell(script: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def watchdog_script(target: Path) -> str:
    quoted = str(target).replace("'", "''")
    return (
        f"$exe = '{quoted}'; "
        "$running = Get-CimInstance Win32_Process -Filter \"Name='AM-CONNECT-Agent.exe'\" | "
        "Where-Object { $_.ExecutablePath -eq $exe }; "
        "if (-not $running) { Start-Process -FilePath $exe -ArgumentList '--run' -WorkingDirectory (Split-Path $exe) }"
    )


def ensure_watchdog(target: Path) -> None:
    """Start the host again within a minute if someone closes it."""
    if os.name != "nt":
        return
    script = (
        f"$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "
        f"'-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command \"{watchdog_script(target)}\"'; "
        "$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date) "
        "-RepetitionInterval (New-TimeSpan -Minutes 1); "
        "$logon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
        "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew; "
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $action -Trigger $repeat, $logon "
        "-Settings $settings -Force | Out-Null"
    )
    try:
        result = _powershell(script)
        if result.returncode != 0:
            log(f"No se pudo registrar el reinicio automatico: {result.stderr.strip()[:300]}")
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"No se pudo registrar el reinicio automatico: {exc}")


def panel_bases(env: dict) -> list[str]:
    bases: list[str] = []
    urls = [env.get("API_URL", "")]
    for raw in [env.get("SERVER_URL", ""), *(env.get("SERVER_URLS") or "").split(",")]:
        url = raw.strip().rstrip("/")
        if url.endswith("/ws"):
            url = url[:-3]
        urls.append(url.replace("wss://", "https://", 1).replace("ws://", "http://", 1))
    for url in urls:
        url = url.strip().rstrip("/")
        if url.startswith(("http://", "https://")) and url not in bases:
            bases.append(url)
    return bases


def _get(url: str, token: str, timeout: float) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": "AM-CONNECT-Host"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise ValueError("Descarga demasiado grande")
    return data


def valid_update(data: bytes, sha256: str) -> bool:
    if len(data) < 1_000_000 or data[:2] != b"MZ":
        return False
    if hashlib.sha256(data).hexdigest() != sha256:
        return False
    return host_install.load_embedded_config_bytes(data) is not None


def check_for_update(env: dict, current_build: str, find_panel=None) -> Path | None:
    """Download the host installer the panel offers when its build differs."""
    token = env.get("DEVICE_TOKEN", "")
    if not token:
        return None
    bases = panel_bases(env)
    if env.get("SERVER_CODE") and find_panel is not None:
        found = find_panel(env["SERVER_CODE"])
        if found:
            bases.insert(0, found.rstrip("/"))
    offer = None
    for base in bases:
        try:
            offer = json.loads(_get(base + "/api/host/update", token, 15))
            break
        except (OSError, ValueError):
            continue
    if not isinstance(offer, dict) or not offer.get("build"):
        log("El panel todavia no ofrece el host de Windows para actualizar.")
        return None
    if offer.get("build") == current_build:
        return None
    sha = str(offer.get("sha256") or "")
    tried = set()
    for base in [offer.get("panel_url", ""), *bases]:
        base = str(base or "").rstrip("/")
        if not base.startswith(("http://", "https://")) or base in tried:
            continue
        tried.add(base)
        try:
            data = _get(base + "/api/host/update/download", token, 120)
        except (OSError, ValueError):
            continue
        if valid_update(data, sha):
            target = state_dir() / "update" / "Instalar AM-CONNECT.exe"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            log(f"Actualizacion {offer['build']} descargada")
            return target
    return None


def launch_update(installer: Path) -> None:
    env = dict(os.environ)
    for name in ("SERVER_URL", "SERVER_URLS", "SERVER_CODE", "DEVICE_ID", "DEVICE_TOKEN", "DEVICE_NAME", "API_URL"):
        env.pop(name, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env["AM_CONNECT_HEADLESS"] = "1"
    subprocess.Popen([str(installer)], cwd=str(installer.parent), close_fds=True, env=env)


def cleanup_update_files() -> None:
    folder = state_dir() / "update"
    if folder.is_dir() and folder.resolve() != host_install.current_executable().parent:
        shutil.rmtree(folder, ignore_errors=True)
