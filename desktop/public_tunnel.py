"""Expose the local panel on a public HTTPS address."""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


TUNNEL_URL_RE = re.compile(
    r"https://(?!admin\.)[a-z0-9.-]+\.(?:trycloudflare\.com|lhr\.life)",
    re.IGNORECASE,
)
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"

_process = None
_log_handle = None
_public_url = ""
_latest = {"url": ""}
_failures = 0
FAILURES_BEFORE_RESTART = 3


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


def find_ssh() -> Path | None:
    found = shutil.which("ssh")
    if found:
        return Path(found)
    windows_ssh = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    if windows_ssh.is_file():
        return windows_ssh
    return None


def parse_tunnel_url(text: str) -> str:
    match = TUNNEL_URL_RE.search(text or "")
    return match.group(0).rstrip("/") if match else ""


def public_url_ready(public_url: str, timeout: float = 8.0) -> bool:
    """True when the public address already opens this panel."""
    if not public_url:
        return False
    request = urllib.request.Request(
        public_url.rstrip("/") + "/health",
        headers={"User-Agent": "AM-CONNECT"},
    )
    context = ssl.create_default_context()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            if response.status != 200:
                return False
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("status") == "healthy"


def stop_public_tunnel() -> None:
    global _process, _log_handle, _public_url
    process = _process
    _process = None
    _public_url = ""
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


def tunnel_process_running() -> bool:
    return _process is not None and _process.poll() is None


def current_public_url() -> str:
    return _public_url or os.environ.get("PUBLIC_URL", "")


def _launch(command: list[str], log_name: str):
    global _process, _log_handle
    log_file = tunnel_dir() / log_name
    handle = log_file.open("w", encoding="utf-8")
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    global _latest
    found = {"url": ""}
    _latest = found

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
            if url and (not found["url"] or url.endswith(".lhr.life")):
                found["url"] = url

    threading.Thread(target=read_output, daemon=True).start()
    _process = process
    _log_handle = handle
    return process, found


def _wait_for_ready_url(process, found: dict, timeout: float) -> str:
    deadline = time.time() + timeout
    public_url = ""
    while time.time() < deadline:
        if process.poll() is not None and not found["url"]:
            return ""
        if found["url"]:
            public_url = found["url"]
            if public_url_ready(public_url):
                return public_url
        time.sleep(1)
    return ""


def _remember(public_url: str) -> str:
    global _public_url
    _public_url = public_url
    public_url_path().write_text(public_url, encoding="utf-8")
    os.environ["PUBLIC_URL"] = public_url
    return public_url


def _start_cloudflare(port: int, timeout: float) -> str:
    binary = ensure_cloudflared()
    process, found = _launch(
        [
            str(binary),
            "tunnel",
            "--no-autoupdate",
            "--protocol",
            "http2",
            "--url",
            f"http://127.0.0.1:{port}",
        ],
        "tunnel.log",
    )
    return _wait_for_ready_url(process, found, timeout)


def _start_localhost_run(port: int, timeout: float) -> str:
    ssh = find_ssh()
    if ssh is None:
        raise RuntimeError("Esta PC no tiene ssh para abrir el acceso publico.")
    known_hosts = tunnel_dir() / "known_hosts"
    process, found = _launch(
        [
            str(ssh),
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            f"UserKnownHostsFile={known_hosts}",
            "-o",
            "ServerAliveInterval=30",
            "-o",
            "ExitOnForwardFailure=yes",
            "-R",
            f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
        ],
        "tunnel-fallback.log",
    )
    return _wait_for_ready_url(process, found, timeout)


def start_public_tunnel(port: int, timeout: float = 45.0) -> str:
    """Start a public tunnel and return an address that already opens the panel."""
    global _failures
    _failures = 0
    stop_public_tunnel()
    cloudflare_error = ""
    try:
        public_url = _start_cloudflare(port, min(timeout, 25.0))
        if public_url:
            return _remember(public_url)
        cloudflare_error = "Cloudflare no abrio la direccion publica."
    except Exception as exc:
        cloudflare_error = str(exc)
    stop_public_tunnel()
    public_url = _start_localhost_run(port, timeout)
    if public_url:
        return _remember(public_url)
    stop_public_tunnel()
    detail = cloudflare_error or "No se pudo abrir el acceso publico."
    raise RuntimeError(f"{detail} Revisa tunnel.log y tunnel-fallback.log.")


def ensure_public_tunnel(port: int) -> str:
    """Keep the published address open, and replace it when it stops working."""
    global _failures
    public_url = current_public_url()
    if tunnel_process_running():
        latest = _latest.get("url") or ""
        if latest and latest != public_url and public_url_ready(latest):
            _failures = 0
            return _remember(latest)
        if public_url_ready(public_url):
            _failures = 0
            return public_url
        _failures += 1
        if _failures < FAILURES_BEFORE_RESTART:
            # A single slow check should not move every store to a new address.
            return public_url
    return start_public_tunnel(port)


atexit.register(stop_public_tunnel)
