#!/usr/bin/env python3
"""Double-click launcher for the AM-CONNECT web panel."""

from __future__ import annotations

import os
import shutil
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path


def runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def log_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AM-CONNECT"
    base.mkdir(parents=True, exist_ok=True)
    return base


def log_path() -> Path:
    return log_dir() / "panel.log"


def port_path() -> Path:
    return log_dir() / "panel.port"


def write_log(text: str) -> None:
    try:
        with log_path().open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
    except OSError:
        return


def ensure_stdio() -> None:
    """Windowed PyInstaller apps set stdout/stderr to None; uvicorn crashes on that."""
    needs_out = sys.stdout is None or not hasattr(sys.stdout, "isatty")
    needs_err = sys.stderr is None or not hasattr(sys.stderr, "isatty")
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


def configure_environment() -> tuple[str, int, str]:
    start = int(os.getenv("PORT", "8000"))
    probe = "127.0.0.1"
    port = _find_bindable_port(start)
    try:
        from windows_firewall import ensure_panel_firewall

        firewall = ensure_panel_firewall(port)
        write_log(firewall.get("detail") or "")
    except Exception as exc:
        write_log(f"No se pudo revisar el firewall: {exc}")
    panel_url = f"http://127.0.0.1:{port}"
    os.environ["USE_SSL"] = "false"
    os.environ["HOST"] = "0.0.0.0"
    os.environ["PORT"] = str(port)
    public = os.environ.get("PUBLIC_URL", "")
    if not public or _loopback(public):
        os.environ.pop("PUBLIC_URL", None)
    os.environ.setdefault(
        "ALLOWED_ORIGINS",
        f"{panel_url},http://localhost:{port}",
    )
    os.environ.setdefault("DEBUG", "false")
    try:
        port_path().write_text(str(port), encoding="utf-8")
    except OSError:
        pass
    return probe, port, panel_url


def _loopback(url: str) -> bool:
    lowered = url.lower()
    return "://127.0.0.1" in lowered or "://localhost" in lowered or "://0.0.0.0" in lowered


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _can_bind(port: int) -> bool:
    """True when Windows will actually let the panel listen on this port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def _find_bindable_port(start: int, span: int = 100) -> int:
    for port in range(start, start + span):
        if _can_bind(port):
            return port
    raise RuntimeError(
        f"Windows no deja usar los puertos {start}-{start + span - 1}."
    )


def wait_for_server(host: str, port: int, timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_open(host, port):
            return True
        time.sleep(0.2)
    return False


def stage_bundled_file(root: Path, name: str) -> None:
    """Keep a bundled helper next to the panel executable."""
    source = root / name
    if not source.is_file():
        return
    destination = Path(sys.executable).resolve().parent / name
    if destination.exists() and destination.stat().st_size == source.stat().st_size:
        return
    try:
        shutil.copy2(source, destination)
    except OSError:
        write_log(f"No se pudo copiar {name} a {destination}")


def stage_bundled_agent(root: Path) -> None:
    """Keep a copy of the store agent next to the panel executable."""
    stage_bundled_file(root, "AM-CONNECT-Agent.exe")
    stage_bundled_file(root, "cloudflared.exe")


def start_server(root: Path, errors: list) -> None:
    try:
        ensure_stdio()
        sys.path.insert(0, str(root / "server"))
        os.chdir(root)
        import asyncio
        import uvicorn
        import main as server_main

        config = uvicorn.Config(
            server_main.app,
            host=os.environ["HOST"],
            port=int(os.environ["PORT"]),
            log_level="info",
            use_colors=False,
            proxy_headers=True,
            forwarded_allow_ips="*",
        )
        server = uvicorn.Server(config)
        write_log(f"Abriendo panel en {os.environ['HOST']}:{os.environ['PORT']}")
        # Signal handlers only work on the main thread. The window uses that
        # thread, so the panel server skips them.
        serve = getattr(server, "_serve", None)
        if serve is None:
            server.install_signal_handlers = lambda: None
            asyncio.run(server.serve())
        else:
            asyncio.run(serve())
    except BaseException as exc:
        errors.append(exc)
        write_log(traceback.format_exc())


def show_window(panel_url: str, store_url: str, remote_url: str = "") -> None:
    import tkinter as tk

    window = tk.Tk()
    window.title("AM-CONNECT")
    window.geometry("580x340")
    window.resizable(False, False)
    state = {"remote_url": remote_url, "store_url": store_url}
    status = tk.Label(window, text="", justify="center", wraplength=520)
    tk.Label(window, text="AM-CONNECT esta abierto", font=("Segoe UI", 16, "bold")).pack(pady=(18, 8))
    status.pack(pady=6)

    def render_status() -> None:
        remote = state["remote_url"]
        remote_line = (
            f"Desde cualquier red o pais abre: {remote}\n"
            if remote
            else "El acceso desde otra red no quedo abierto. Las tiendas de esta red si pueden conectar.\n"
        )
        status.config(
            text=(
                f"Panel en esta PC: {panel_url}\n"
                f"{remote_line}"
                f"Las tiendas se conectan a: {state['store_url']}\n"
                "Nadie en la otra PC tiene que aceptar. Connect entra directo.\n"
                "Deja esta ventana abierta."
            )
        )

    def copy_remote_url() -> None:
        remote = state["remote_url"]
        if not remote:
            return
        window.clipboard_clear()
        window.clipboard_append(remote)
        window.update()

    def watch_remote_url() -> None:
        def check() -> None:
            try:
                from public_tunnel import ensure_public_tunnel

                port = int(os.environ.get("PORT", "8000"))
                fresh = ensure_public_tunnel(port)
            except Exception as exc:
                write_log(f"El acceso publico se interrumpio: {exc}")
                fresh = ""

            def apply() -> None:
                if fresh and fresh != state["remote_url"]:
                    state["remote_url"] = fresh
                    state["store_url"] = fresh
                    write_log(f"Acceso publico actualizado: {fresh}")
                    render_status()
                window.after(20000, watch_remote_url)

            window.after(0, apply)

        threading.Thread(target=check, daemon=True).start()

    render_status()
    buttons = tk.Frame(window)
    buttons.pack(pady=12)
    tk.Button(
        buttons,
        text="Abrir panel",
        command=lambda: webbrowser.open(state["remote_url"] or panel_url),
        width=16,
        height=2,
    ).pack(side="left", padx=6)
    tk.Button(
        buttons,
        text="Copiar direccion",
        command=copy_remote_url,
        width=16,
        height=2,
    ).pack(side="left", padx=6)
    window.after(20000, watch_remote_url)
    def close_panel() -> None:
        try:
            from public_tunnel import stop_public_tunnel

            stop_public_tunnel()
        except Exception:
            pass
        window.destroy()

    window.protocol("WM_DELETE_WINDOW", close_panel)
    window.mainloop()


def open_remote_access(port: int) -> str:
    if "--headless" in sys.argv or "--serve" in sys.argv or os.getenv("AM_CONNECT_NO_TUNNEL") == "1":
        return ""
    configured = os.environ.get("PUBLIC_URL", "")
    if configured and not _loopback(configured):
        return configured.rstrip("/")
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from public_tunnel import start_public_tunnel

        public_url = start_public_tunnel(port)
        write_log(f"Acceso publico: {public_url}")
        return public_url
    except Exception as exc:
        write_log(f"No se pudo abrir el acceso publico: {exc}")
        return ""


def _store_url(root: Path, port: int) -> str:
    sys.path.insert(0, str(root / "server"))
    from paths import detect_lan_ip

    lan_ip = detect_lan_ip()
    if lan_ip:
        return f"http://{lan_ip}:{port}"
    return f"http://127.0.0.1:{port}"


def _failure_message(errors: list) -> str:
    detail = str(errors[0]).strip() if errors else "El servidor no arranco."
    return (
        "No se pudo abrir el panel.\n\n"
        f"{detail}\n\n"
        f"El detalle quedo en:\n{log_path()}"
    )


def _run_headless(root: Path, host: str, port: int, public_url: str) -> None:
    errors: list = []
    thread = threading.Thread(target=start_server, args=(root, errors), daemon=True)
    thread.start()
    if wait_for_server(host, port, timeout=90):
        write_log(f"Panel listo en {public_url}")
        print(f"AM-CONNECT listo en {public_url}", flush=True)
        thread.join()
        return
    if not errors and thread.is_alive():
        errors.append(RuntimeError("El panel tardo demasiado en arrancar."))
    write_log(_failure_message(errors))
    raise SystemExit(1)


def main() -> None:
    ensure_stdio()
    headless = "--headless" in sys.argv or "--serve" in sys.argv

    try:
        root = runtime_root()
        stage_bundled_agent(root)
        host, port, public_url = configure_environment()
    except Exception as exc:
        write_log(traceback.format_exc())
        if headless:
            raise SystemExit(1) from exc
        import tkinter as tk
        from tkinter import messagebox

        fail = tk.Tk()
        fail.withdraw()
        messagebox.showerror("AM-CONNECT", _failure_message([exc]))
        return

    if headless:
        _run_headless(root, host, port, public_url)
        return

    import tkinter as tk
    from tkinter import messagebox

    errors: list = []
    thread = threading.Thread(target=start_server, args=(root, errors), daemon=True)
    thread.start()

    splash = tk.Tk()
    splash.title("AM-CONNECT")
    splash.geometry("360x120")
    splash.resizable(False, False)
    tk.Label(splash, text="Abriendo el panel...", font=("Segoe UI", 14)).pack(pady=28)
    splash.update()

    deadline = time.time() + 90
    while time.time() < deadline:
        if _port_open(host, port):
            for child in splash.winfo_children():
                child.destroy()
            tk.Label(
                splash,
                text="Abriendo acceso desde cualquier red...",
                font=("Segoe UI", 12),
                wraplength=320,
            ).pack(pady=28)
            splash.update()
            remote_box = {"url": ""}

            def open_tunnel() -> None:
                remote_box["url"] = open_remote_access(port)

            tunnel_thread = threading.Thread(target=open_tunnel, daemon=True)
            tunnel_thread.start()
            while tunnel_thread.is_alive():
                splash.update()
                time.sleep(0.2)
            splash.destroy()
            remote_url = remote_box["url"]
            store_url = remote_url or _store_url(root, port)
            webbrowser.open(public_url)
            show_window(public_url, store_url, remote_url)
            return
        if errors or not thread.is_alive():
            break
        splash.update()
        time.sleep(0.2)

    splash.destroy()
    if not errors and thread.is_alive():
        errors.append(RuntimeError("El panel tardo demasiado en arrancar."))
    fail = tk.Tk()
    fail.withdraw()
    messagebox.showerror("AM-CONNECT", _failure_message(errors), parent=fail)
    fail.destroy()


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    try:
        main()
    except Exception:
        write_log(traceback.format_exc())
        raise
