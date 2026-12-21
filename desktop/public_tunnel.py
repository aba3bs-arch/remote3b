"""Expose the local panel on a public HTTPS address."""

from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path


TUNNEL_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"

_process = None
_log_handle = None


def tunnel_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AM-CONNECT"
    base.mkdir(parents=True, exist_ok=True)
    return base


def public_url_path() -> Path:
    return tunnel_dir() / "public.url"


def find_cloudflared() -> Path | None:
    names = ["cloudflared.exe", "cloudflared"]
    folders = []
    if getattr(sys, "frozen", False):
        folders.append(Path(sys.executable).resolve().parent)
        folders.append(Path(getattr(sys, "_MEIPASS", "")))
    folders.append(Path(__file__).resolve().parent)
    folders.append(tunnel_dir())
    for folder in folders:
        if not folder:
            continue
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return candidate
    found = shutil.which("cloudflared")
    return Path(found) if found else None


def ensure_cloudflared() -> Path:
    existing = find_cloudflared()
    if existing is not None:
        return existing
    if os.name != "nt":
        raise RuntimeError("cloudflared no esta instalado.")
    destination = tunnel_dir() / "cloudflared.exe"
    urllib.request.urlretrieve(CLOUDFLARED_URL, destination)
    if not destination.is_file() or destination.stat().st_size < 1_000_000:
        raise RuntimeError("No se pudo descargar el acceso publico.")
    return destination


def parse_tunnel_url(text: str) -> str:
    match = TUNNEL_URL_RE.search(text or "")
    return match.group(0).rstrip("/") if match else ""


def stop_public_tunnel() -> None:
    global _process, _log_handle
    process = _process
    _process = None
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
    if _log_handle is not None:
        try:
            _log_handle.close()
        except OSError:
            pass
        _log_handle = None


def start_public_tunnel(port: int, timeout: float = 45.0) -> str:
    """Start a public tunnel and return its HTTPS URL."""
    global _process, _log_handle
    stop_public_tunnel()
    binary = ensure_cloudflared()
    log_file = tunnel_dir() / "tunnel.log"
    handle = log_file.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            str(binary),
            "tunnel",
            "--no-autoupdate",
            "--url",
            f"http://127.0.0.1:{port}",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    found = {"url": ""}

    def read_output() -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            try:
                handle.write(line)
                handle.flush()
            except OSError:
                pass
            url = parse_tunnel_url(line)
            if url and not found["url"]:
                found["url"] = url

    threading.Thread(target=read_output, daemon=True).start()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if found["url"]:
            break
        if process.poll() is not None:
            break
        time.sleep(0.2)
    public_url = found["url"]
    if not public_url:
        process.terminate()
        handle.close()
        raise RuntimeError("No se pudo abrir el acceso publico. Revisa tunnel.log.")
    public_url_path().write_text(public_url, encoding="utf-8")
    os.environ["PUBLIC_URL"] = public_url
    _process = process
    _log_handle = handle
    return public_url


atexit.register(stop_public_tunnel)
