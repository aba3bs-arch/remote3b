"""Build the store host installer package downloaded from the panel."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path


INSTALLER_EXE_NAME = "Instalar AM-CONNECT.exe"
HOST_CONFIG_NAME = "host.json"


def safe_package_stem(device_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (device_name or "sucursal").strip())
    cleaned = cleaned.strip("-._") or "sucursal"
    return f"AM-CONNECT-Host-{cleaned}"


def build_host_setup_zip(agent_exe: Path, config: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(agent_exe, INSTALLER_EXE_NAME)
        archive.writestr(HOST_CONFIG_NAME, json.dumps(config, indent=2, ensure_ascii=False))
        archive.writestr(
            "LEEME.txt",
            "\n".join(
                [
                    "AM-CONNECT - instalador del host de sucursal",
                    "",
                    "1. Extrae esta carpeta en la PC de la tienda.",
                    "2. Abre Instalar AM-CONNECT.exe.",
                    "3. Acepta la instalacion. El host queda iniciado y arranca con Windows.",
                    "",
                    "La PC de la tienda tiene que alcanzar la direccion del panel.",
                    "",
                ]
            ),
        )
    return buffer.getvalue()
