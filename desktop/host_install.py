"""Install the store host the way a RemotePC-style installer does."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


HOST_CONFIG_NAME = "host.json"
INSTALLED_EXE_NAME = "AM-CONNECT-Agent.exe"


def install_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AM-CONNECT" / "agent"
    base.mkdir(parents=True, exist_ok=True)
    return base


def installed_exe() -> Path:
    return install_dir() / INSTALLED_EXE_NAME


def sidecar_config_path(folder: Path) -> Path:
    return folder / HOST_CONFIG_NAME


def _valid_config(data: object) -> dict | None:
    if not isinstance(data, dict):
        return None
    if not data.get("device_token") or not data.get("device_id") or not data.get("server_url"):
        return None
    return data


def load_sidecar_config(folder: Path) -> dict | None:
    path = sidecar_config_path(folder)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return _valid_config(data)


def load_embedded_config_bytes(data: bytes) -> dict | None:
    magic = b"\nAMCONNECTHOST1\n"
    marker = data.rfind(magic)
    if marker < 0:
        return None
    start = marker + len(magic)
    if start + 4 > len(data):
        return None
    length = int.from_bytes(data[start : start + 4], "big")
    raw = data[start + 4 : start + 4 + length]
    if len(raw) != length:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return _valid_config(payload)


def load_embedded_config(executable: Path) -> dict | None:
    """Read the store settings the panel appended to this installer."""
    try:
        return load_embedded_config_bytes(executable.read_bytes())
    except OSError:
        return None


def load_installer_config(folder: Path, executable: Path) -> dict | None:
    return load_embedded_config(executable) or load_sidecar_config(folder)


def write_agent_env(config: dict, folder: Path | None = None) -> Path:
    target_dir = folder or install_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    env_path = target_dir / ".env"
    urls = config.get("server_urls") or [config["server_url"]]
    if isinstance(urls, str):
        urls = [urls]
    joined = ",".join(str(item).strip() for item in urls if str(item).strip())
    lines = [
        f"SERVER_URL={config['server_url']}",
        f"SERVER_URLS={joined or config['server_url']}",
        f"DEVICE_ID={config['device_id']}",
        f"DEVICE_TOKEN={config['device_token']}",
        f"DEVICE_NAME={config.get('device_name') or config['device_id']}",
        f"SERVER_CODE={config.get('server_code') or ''}",
        f"API_URL={config.get('api_url') or ''}",
        "AM_CONNECT_UPLOAD_DIR=client/downloads",
        "",
    ]
    env_path.write_text("\n".join(lines), encoding="utf-8")
    return env_path


def normalize_panel_url(value: str) -> str:
    text = (value or "").strip().rstrip("/")
    if text and "://" not in text:
        text = "http://" + text
    return text


def fetch_host_config(panel_url: str, install_code: str) -> dict:
    base = normalize_panel_url(panel_url)
    code = (install_code or "").strip()
    if not base or not code:
        raise ValueError("Escribe la direccion del panel y el codigo de instalacion.")
    query = urllib.parse.urlencode({"code": code})
    url = f"{base}/install/host-config?{query}"
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ValueError("El panel no reconocio ese codigo de instalacion.") from exc
    except urllib.error.URLError as exc:
        raise ValueError("No se pudo conectar con el panel. Revisa la direccion.") from exc
    if not payload.get("device_token"):
        raise ValueError("El panel no devolvio la configuracion del host.")
    return payload


def stop_installed_host(destination: Path) -> None:
    """Close the host already running from this folder so it can be replaced."""
    try:
        import psutil
    except ImportError:
        return
    target = os.path.normcase(str(destination.resolve()))
    running = []
    for process in psutil.process_iter(["pid", "exe"]):
        try:
            exe = process.info.get("exe")
            if process.info.get("pid") == os.getpid() or not exe:
                continue
            if os.path.normcase(str(Path(exe).resolve())) == target:
                process.kill()
                running.append(process)
        except (psutil.Error, OSError):
            continue
    if running:
        psutil.wait_procs(running, timeout=10)


def copy_installer_exe(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() == destination.resolve():
        return
    stop_installed_host(destination)
    for attempt in range(10):
        try:
            shutil.copy2(source, destination)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.5)


def create_startup_shortcut(target: Path) -> None:
    if os.name != "nt":
        return
    startup = Path(os.environ.get("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True, exist_ok=True)
    shortcut = startup / "AM-CONNECT Host.lnk"
    script = (
        "$shell = New-Object -ComObject WScript.Shell; "
        f"$link = $shell.CreateShortcut('{shortcut}'); "
        f"$link.TargetPath = '{target}'; "
        "$link.Arguments = '--run'; "
        f"$link.WorkingDirectory = '{target.parent}'; "
        "$link.Description = 'AM-CONNECT Host'; "
        "$link.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        check=True,
        capture_output=True,
        text=True,
    )


def launch_installed_host(target: Path) -> None:
    env = dict(os.environ)
    for name in ("SERVER_URL", "SERVER_URLS", "SERVER_CODE", "DEVICE_ID", "DEVICE_TOKEN", "DEVICE_NAME"):
        env.pop(name, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(
        [str(target), "--run"],
        cwd=str(target.parent),
        close_fds=True,
        env=env,
    )


def install_host(config: dict, source_exe: Path) -> Path:
    destination = installed_exe()
    copy_installer_exe(source_exe, destination)
    write_agent_env(config)
    try:
        (install_dir().parent / "agent-server.json").unlink()
    except OSError:
        pass
    create_startup_shortcut(destination)
    return destination


def current_executable() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return Path(__file__).resolve()
