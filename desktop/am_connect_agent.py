#!/usr/bin/env python3
"""Windows agent entrypoint for the packaged AM-CONNECT-Agent.exe."""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

from dotenv import load_dotenv

MISSING_TOKEN_MESSAGE = (
    "Este programa no se abre con doble clic.\n\n"
    "En la PC principal abre AM-CONNECT, pulsa Agregar equipo, "
    "copia el comando y pegalo en PowerShell en esta sucursal. "
    "Eso deja el agente conectado y lo inicia con Windows."
)


def runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def exe_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def log_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AM-CONNECT"
    base.mkdir(parents=True, exist_ok=True)
    return base / "agent.log"


def write_log(text: str) -> None:
    try:
        with log_path().open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
    except OSError:
        return


def ensure_stdio() -> None:
    needs_out = sys.stdout is None or not hasattr(sys.stdout, "write")
    needs_err = sys.stderr is None or not hasattr(sys.stderr, "write")
    needs_in = sys.stdin is None
    if not (needs_out or needs_err or needs_in):
        return
    try:
        stream = log_path().open("a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if needs_out:
        sys.stdout = stream
    if needs_err:
        sys.stderr = stream
    if needs_in:
        try:
            sys.stdin = open(os.devnull, "r", encoding="utf-8")
        except OSError:
            pass


def _interactive_console() -> bool:
    try:
        return bool(
            sys.stdin is not None
            and sys.stdout is not None
            and sys.stdin.isatty()
            and sys.stdout.isatty()
        )
    except Exception:
        return False


def show_error(message: str) -> None:
    write_log(message)
    try:
        print(message, flush=True)
    except Exception:
        pass
    if _interactive_console():
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("AM-CONNECT Agente", message)
            root.destroy()
        except Exception:
            pass
        _pause_if_console()


def _pause_if_console() -> None:
    try:
        if _interactive_console():
            input("Pulsa Enter para cerrar...")
    except Exception:
        return


def load_settings() -> None:
    load_dotenv(exe_dir() / ".env")
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AM-CONNECT" / "agent" / ".env"
    load_dotenv(local)
    load_dotenv()

    args = sys.argv[1:]
    for index, item in enumerate(args):
        if item in {"--server", "-s"} and index + 1 < len(args):
            os.environ["SERVER_URL"] = args[index + 1]
        elif item in {"--device", "-d"} and index + 1 < len(args):
            os.environ["DEVICE_ID"] = args[index + 1]
        elif item in {"--token", "-t"} and index + 1 < len(args):
            os.environ["DEVICE_TOKEN"] = args[index + 1]
        elif item in {"--name", "-n"} and index + 1 < len(args):
            os.environ["DEVICE_NAME"] = args[index + 1]


def main() -> None:
    ensure_stdio()
    root = runtime_root()
    sys.path.insert(0, str(root / "client"))
    os.chdir(exe_dir())
    load_settings()

    if not os.getenv("DEVICE_TOKEN"):
        show_error(MISSING_TOKEN_MESSAGE)
        sys.exit(1)

    print("AM-CONNECT agente de sucursal", flush=True)
    print(f"Servidor: {os.getenv('SERVER_URL', '')}", flush=True)
    print("No cierres esta ventana.", flush=True)
    write_log(
        "Agente iniciado "
        f"device={os.getenv('DEVICE_ID', '')} server={os.getenv('SERVER_URL', '')}"
    )

    import asyncio
    import agent as agent_module

    asyncio.run(agent_module.main())


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    try:
        main()
    except Exception:
        show_error(traceback.format_exc())
        sys.exit(1)
