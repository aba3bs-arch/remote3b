"""Read the store connection baked into a panel-generated installer."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from host_setup import read_embedded_host_config


def main() -> None:
    installer = Path(os.environ["TEMP"]) / "Instalar-AM-CONNECT.exe"
    expected_id = os.environ["AM_CONNECT_DEVICE_ID"]
    config = read_embedded_host_config(installer)
    if not config or config.get("device_id") != expected_id:
        raise SystemExit("El instalador no trae la conexion de esta sucursal")
    if "127.0.0.1" in str(config.get("server_url") or ""):
        raise SystemExit("El instalador apunta a esta misma PC en vez de a la red")
    output = Path(os.environ["TEMP"]) / "am-connect-host.json"
    output.write_text(json.dumps(config), encoding="utf-8")


if __name__ == "__main__":
    main()
