#!/usr/bin/env python3
"""Runtime paths for source installs and frozen Windows executables."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def runtime_root() -> Path:
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def executable_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return runtime_root()


def user_data_dir() -> Path:
    configured = os.getenv("AM_CONNECT_DATA_DIR")
    if configured:
        return Path(configured)
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "AM-CONNECT" / "data"
    return Path.home() / ".am-connect" / "data"


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower().strip("[]")
    return host in _LOOPBACK_HOSTS


def _usable_lan_ip(ip: str) -> bool:
    if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
        return False
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        nums = [int(part) for part in parts]
    except ValueError:
        return False
    if any(num < 0 or num > 255 for num in nums):
        return False
    if nums[0] >= 224:
        return False
    if nums == [255, 255, 255, 255]:
        return False
    return True


def detect_lan_ip() -> str:
    """Best-effort address other PCs on this network can use to reach us."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
    except OSError:
        ip = ""
    if _usable_lan_ip(ip):
        return ip
    for candidate in list_lan_ips():
        return candidate
    return ""


def list_lan_ips() -> list[str]:
    """Every IPv4 address another PC might use to reach this panel."""
    found: list[str] = []

    def add(ip: str) -> None:
        if _usable_lan_ip(ip) and ip not in found:
            found.append(ip)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            add(sock.getsockname()[0])
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass

    if os.name == "nt":
        _add_windows_ips(add)
    else:
        _add_posix_ips(add)
    return found


def _add_windows_ips(add) -> None:
    import re

    try:
        output = subprocess.check_output(
            ["ipconfig"],
            text=True,
            errors="ignore",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return
    for ip in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", output):
        if ip.startswith("255."):
            continue
        add(ip)


def _add_posix_ips(add) -> None:
    try:
        import fcntl
        import struct
    except ImportError:
        return
    try:
        names = os.listdir("/sys/class/net")
    except OSError:
        return
    for name in names:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            packed = fcntl.ioctl(sock.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))
            add(socket.inet_ntoa(packed[20:24]))
        except OSError:
            continue
        finally:
            sock.close()


def agent_search_dirs() -> list[Path]:
    """Folders that may hold AM-CONNECT-Agent.exe."""
    folders = [executable_dir(), Path.cwd(), runtime_root(), runtime_root() / "dist"]
    if sys.argv and sys.argv[0]:
        folders.insert(1, Path(sys.argv[0]).resolve().parent)
    unique: list[Path] = []
    for folder in folders:
        resolved = folder.resolve()
        if resolved not in unique:
            unique.append(resolved)
    return unique


def agent_exe_candidates() -> list[Path]:
    names = ("AM-CONNECT-Agent.exe", "AM-CONNECT-Agent")
    return [folder / name for folder in agent_search_dirs() for name in names]


def is_windows_executable(path: Path) -> bool:
    """True when the file is a Windows PE program, not a Linux binary renamed to .exe."""
    try:
        with path.open("rb") as handle:
            return handle.read(2) == b"MZ"
    except OSError:
        return False


def windows_agent_exe() -> Path | None:
    for candidate in agent_exe_candidates():
        if candidate.is_file() and is_windows_executable(candidate):
            return candidate
    return None
