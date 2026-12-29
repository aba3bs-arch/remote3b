#!/usr/bin/env python3
"""Windows host entrypoint for the packaged AM-CONNECT store agent."""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

from dotenv import load_dotenv

from host_install import (
    current_executable,
    fetch_host_config,
    install_dir,
    install_host,
    installed_exe,
    launch_installed_host,
    load_installer_config,
)

SETUP_MESSAGE = (
    "Abre Instalar AM-CONNECT.exe para instalar el host de esta sucursal. "
    "En el panel, registra el equipo y descarga el instalador."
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


def headless() -> bool:
    return os.getenv("AM_CONNECT_HEADLESS", "").strip() in {"1", "true", "yes"}


def show_message(title: str, message: str, error: bool = False) -> None:
    write_log(message)
    try:
        print(message, flush=True)
    except Exception:
        pass
    if headless():
        return
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        if error:
            messagebox.showerror(title, message)
        else:
            messagebox.showinfo(title, message)
        root.destroy()
    except Exception:
        pass


def load_settings() -> None:
    load_dotenv(exe_dir() / ".env")
    load_dotenv(install_dir() / ".env")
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


def prompt_for_setup() -> dict | None:
    import tkinter as tk
    from tkinter import messagebox

    result: dict | None = None
    window = tk.Tk()
    window.title("Instalar AM-CONNECT")
    window.geometry("460x280")
    window.resizable(False, False)

    tk.Label(window, text="Instalar el host de esta sucursal", font=("Segoe UI", 14, "bold")).pack(pady=(16, 6))
    tk.Label(
        window,
        text="En el panel pulsa Agregar equipo, copia el codigo y la direccion, y pegalos aqui.",
        wraplength=420,
        justify="center",
    ).pack(pady=(0, 10))

    form = tk.Frame(window)
    form.pack(fill="x", padx=24)
    tk.Label(form, text="Direccion del panel").pack(anchor="w")
    panel_entry = tk.Entry(form)
    panel_entry.pack(fill="x", pady=(0, 8))
    tk.Label(form, text="Codigo de instalacion").pack(anchor="w")
    code_entry = tk.Entry(form)
    code_entry.pack(fill="x")

    def submit() -> None:
        nonlocal result
        try:
            result = fetch_host_config(panel_entry.get(), code_entry.get())
        except ValueError as exc:
            messagebox.showerror("Instalar AM-CONNECT", str(exc), parent=window)
            return
        window.destroy()

    tk.Button(window, text="Instalar", command=submit, width=16, height=2).pack(pady=16)
    panel_entry.focus_set()
    window.mainloop()
    return result


def status_file() -> Path:
    return log_path().parent / "agent-status.txt"


def show_status_window() -> None:
    if headless():
        return
    try:
        import tkinter as tk
    except Exception:
        return

    window = tk.Tk()
    window.title("AM-CONNECT Host")
    window.geometry("520x180")
    window.resizable(False, False)
    label = tk.Label(
        window,
        text="Conectando con el panel...",
        wraplength=480,
        justify="center",
        font=("Segoe UI", 11),
    )
    label.pack(expand=True, padx=16, pady=16)

    def refresh() -> None:
        try:
            text = status_file().read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            label.config(text=text)
        window.after(1000, refresh)

    refresh()
    window.mainloop()


def run_agent() -> None:
    if not os.getenv("DEVICE_TOKEN"):
        show_message("AM-CONNECT", SETUP_MESSAGE, error=True)
        sys.exit(1)

    write_log(
        "Host iniciado "
        f"device={os.getenv('DEVICE_ID', '')} server={os.getenv('SERVER_URL', '')}"
    )
    root = runtime_root()
    sys.path.insert(0, str(root / "client"))
    import threading
    import asyncio
    import agent as agent_module

    if not headless():
        threading.Thread(target=show_status_window, daemon=True).start()
    asyncio.run(agent_module.main())


def apply_config(config: dict) -> None:
    os.environ["SERVER_URL"] = config["server_url"]
    urls = config.get("server_urls") or [config["server_url"]]
    if isinstance(urls, str):
        urls = [urls]
    os.environ["SERVER_URLS"] = ",".join(str(item).strip() for item in urls if str(item).strip())
    os.environ["DEVICE_ID"] = config["device_id"]
    os.environ["DEVICE_TOKEN"] = config["device_token"]
    os.environ["DEVICE_NAME"] = config.get("device_name") or config["device_id"]
    os.environ["SERVER_CODE"] = config.get("server_code") or ""


def perform_install(config: dict) -> None:
    source = current_executable()
    destination = install_host(config, source)
    apply_config(config)
    if source != destination:
        launch_installed_host(destination)
        show_message(
            "AM-CONNECT",
            "Host instalado. Esta PC ya puede aparecer en el panel.\n"
            "El host se iniciara solo con Windows.",
        )
        return
    run_agent()


def main() -> None:
    ensure_stdio()
    os.chdir(exe_dir())

    if "--setup-check" in sys.argv:
        write_log(SETUP_MESSAGE)
        print(SETUP_MESSAGE, flush=True)
        raise SystemExit(1)

    packaged = load_installer_config(exe_dir(), current_executable())
    already_installed = current_executable() == installed_exe().resolve()
    if packaged and "--run" not in sys.argv and not already_installed:
        perform_install(packaged)
        return

    load_settings()
    if packaged and not os.getenv("DEVICE_TOKEN"):
        apply_config(packaged)
    if "--run" in sys.argv or os.getenv("DEVICE_TOKEN"):
        run_agent()
        return

    try:
        config = prompt_for_setup()
    except Exception:
        show_message("AM-CONNECT", SETUP_MESSAGE, error=True)
        raise SystemExit(1)
    if not config:
        raise SystemExit(1)
    perform_install(config)


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        show_message("AM-CONNECT", traceback.format_exc(), error=True)
        raise SystemExit(1)
