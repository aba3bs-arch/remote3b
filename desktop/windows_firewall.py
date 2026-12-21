"""Allow store computers to reach the AM-CONNECT panel on Windows."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


RULE_NAME = "AM-CONNECT Panel"


def status_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AM-CONNECT"
    base.mkdir(parents=True, exist_ok=True)
    return base / "firewall.json"


def write_status(allowed: bool | None, detail: str) -> None:
    try:
        status_path().write_text(
            json.dumps({"allowed": allowed, "detail": detail}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        return


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def ensure_panel_firewall(port: int) -> dict:
    """Open the panel port so a store PC can connect back to this computer."""
    if os.name != "nt":
        result = {"allowed": True, "detail": "No Windows firewall on this system."}
        write_status(True, result["detail"])
        return result

    exe = str(Path(sys.executable).resolve())
    _run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={RULE_NAME}"])
    program = _run(
        [
            "netsh",
            "advfirewall",
            "firewall",
            "add",
            "rule",
            f"name={RULE_NAME}",
            "dir=in",
            "action=allow",
            f"program={exe}",
            "enable=yes",
            "profile=any",
        ]
    )
    port_rule = _run(
        [
            "netsh",
            "advfirewall",
            "firewall",
            "add",
            "rule",
            f"name={RULE_NAME} Port",
            "dir=in",
            "action=allow",
            "protocol=TCP",
            f"localport={port}",
            "profile=any",
        ]
    )
    allowed = program.returncode == 0 or port_rule.returncode == 0
    if allowed:
        detail = f"Windows permite conexiones de las tiendas al puerto {port}."
    else:
        detail = (
            "Windows Firewall puede bloquear a las tiendas. "
            "Abre AM-CONNECT como administrador una vez, o permite la app en redes privadas y publicas."
        )
        output = (program.stderr or program.stdout or port_rule.stderr or port_rule.stdout or "").strip()
        if output:
            detail = f"{detail} {output}"
    write_status(allowed, detail)
    return {"allowed": allowed, "detail": detail}
