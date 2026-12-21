"""Build the store host installer downloaded from the panel."""

from __future__ import annotations

import json
import re
from pathlib import Path


INSTALLER_EXE_NAME = "Instalar AM-CONNECT.exe"
HOST_CONFIG_NAME = "host.json"
CONFIG_MAGIC = b"\nAMCONNECTHOST1\n"


def safe_package_stem(device_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (device_name or "sucursal").strip())
    cleaned = cleaned.strip("-._") or "sucursal"
    return f"Instalar-AM-CONNECT-{cleaned}"


def embed_host_config(exe_bytes: bytes, config: dict) -> bytes:
    """Append store settings to the installer so one downloaded exe can connect."""
    payload = json.dumps(config, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > 1_000_000:
        raise ValueError("La configuracion del host es demasiado grande.")
    return exe_bytes + CONFIG_MAGIC + len(payload).to_bytes(4, "big") + payload


def read_embedded_host_config(source: Path | bytes) -> dict | None:
    data = source if isinstance(source, (bytes, bytearray)) else Path(source).read_bytes()
    marker = data.rfind(CONFIG_MAGIC)
    if marker < 0:
        return None
    start = marker + len(CONFIG_MAGIC)
    if start + 4 > len(data):
        return None
    length = int.from_bytes(data[start : start + 4], "big")
    raw = data[start + 4 : start + 4 + length]
    if len(raw) != length:
        return None
    try:
        config = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(config, dict):
        return None
    if not config.get("device_token") or not config.get("device_id") or not config.get("server_url"):
        return None
    return config


def build_host_installer_exe(agent_exe: Path, config: dict) -> bytes:
    return embed_host_config(agent_exe.read_bytes(), config)
