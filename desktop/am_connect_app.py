#!/usr/bin/env python3
"""Double-click launcher for the AM-CONNECT web panel."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

_instance_lock = None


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


def acquire_instance_lock() -> bool:
    """Only one panel server may use this PC's saved branches at a time."""
    global _instance_lock
    handle = (log_dir() / "panel.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    _instance_lock = handle
    return True


def _get_json(url: str, timeout: float) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "AM-CONNECT"})
    try:
        if _loopback(url):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            opened = opener.open(request, timeout=timeout)
        else:
            opened = urllib.request.urlopen(request, timeout=timeout)
        with opened as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _discovery():
    folder = str(runtime_root() / "client")
    if folder not in sys.path:
        sys.path.append(folder)
    import discovery

    return discovery


def is_panel_running(base_url: str, timeout: float = 3.0) -> bool:
    request = urllib.request.Request(
        base_url.rstrip("/") + "/health",
        headers={"User-Agent": "AM-CONNECT"},
    )
    try:
        if _loopback(base_url):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            opened = opener.open(request, timeout=timeout)
        else:
            opened = urllib.request.urlopen(request, timeout=timeout)
        with opened as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("status") == "healthy" and "connected_devices" in payload


def running_panel_url() -> str:
    """Address of a panel server already open on this PC, if any."""
    candidates = []
    try:
        candidates.append(int(port_path().read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        pass
    try:
        candidates.append(int(os.getenv("PORT", "8000")))
    except ValueError:
        candidates.append(8000)
    for port in dict.fromkeys(candidates):
        url = f"http://127.0.0.1:{port}"
        if _port_open("127.0.0.1", port) and is_panel_running(url):
            return url
    return ""


def mode_path() -> Path:
    return log_dir() / "launcher.json"


def load_mode() -> dict:
    try:
        payload = json.loads(mode_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_mode(mode: str, viewer_url: str = "", viewer_code: str = "") -> None:
    previous = load_mode()
    payload = {"mode": mode, "viewer_url": viewer_url or previous.get("viewer_url", "")}
    code = viewer_code if viewer_url else previous.get("viewer_code", "")
    if code:
        payload["viewer_code"] = code
    try:
        mode_path().write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


def normalize_viewer_url(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    try:
        parsed = urlparse(text)
        parsed.port
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or " " in parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def resolve_viewer(value: str) -> tuple[str, str]:
    """Return (address, server code) for a pasted address or fixed server code."""
    discovery = _discovery()
    text = (value or "").strip()
    key = discovery.decode_code(text)
    if key is not None:
        code = discovery.encode_code(key)
        url = discovery.find_address(code)
        if url and is_panel_running(url, timeout=10):
            return url, code
        return "", code
    url = normalize_viewer_url(text)
    if not url or not is_panel_running(url, timeout=10):
        return "", ""
    info = _get_json(url + "/api/connect-info", 10)
    code = info.get("server_code") or ""
    return url, code if discovery.decode_code(code) else ""


def try_saved_viewer() -> bool:
    """Reopen the last viewer session when this PC already knows the server."""
    saved = load_mode()
    if saved.get("mode") != "viewer":
        return False
    value = (saved.get("viewer_code") or saved.get("viewer_url") or "").strip()
    if not value:
        return False
    url, code = resolve_viewer(value)
    if not url:
        write_log("No se pudo reabrir el visor con el codigo guardado.")
        return False
    save_mode("viewer", url, code)
    webbrowser.open(url)
    return True


def choose_mode() -> str:
    """Ask whether this PC is the main server or a viewer of another one."""
    import tkinter as tk

    saved = load_mode()
    choice = {"mode": ""}
    window = tk.Tk()
    window.title("AM-CONNECT")
    window.geometry("560x420")
    window.resizable(False, False)

    tk.Label(window, text="AM-CONNECT", font=("Segoe UI", 16, "bold")).pack(pady=(16, 6))
    tk.Label(
        window,
        text="Las sucursales se guardan en el servidor principal.\nDesde otra computadora entra como visor.",
        justify="center",
    ).pack()

    def start_server_mode() -> None:
        choice["mode"] = "server"
        save_mode("server")
        window.destroy()

    tk.Button(
        window,
        text="Abrir como servidor principal en esta PC",
        command=start_server_mode,
        width=42,
        height=2,
    ).pack(pady=14)

    viewer = tk.LabelFrame(window, text="Entrar como visor", padx=12, pady=10)
    viewer.pack(fill="x", padx=24)
    tk.Label(viewer, text="Pega el codigo fijo (AMC-...) o la direccion del servidor principal:").pack(anchor="w")
    address = tk.Entry(viewer)
    address.insert(0, saved.get("viewer_code") or saved.get("viewer_url", ""))
    address.pack(fill="x", pady=6)
    message = tk.Label(viewer, text="", fg="#a33", wraplength=470)

    def open_viewer(_event=None) -> None:
        value = address.get().strip()
        if not _discovery().decode_code(value) and not normalize_viewer_url(value):
            message.config(text="Escribe el codigo o la direccion del servidor principal.", fg="#a33")
            return
        message.config(text="Buscando el servidor principal...", fg="#333")
        window.update()
        url, code = resolve_viewer(value)
        if not url:
            message.config(
                text="No se encontro el servidor principal. Revisa que siga abierto y copia su codigo o su direccion actual.",
                fg="#a33",
            )
            return
        choice["mode"] = "viewer"
        save_mode("viewer", url, code)
        webbrowser.open(url)
        window.destroy()

    address.bind("<Return>", open_viewer)
    tk.Button(viewer, text="Entrar como visor", command=open_viewer, width=22, height=1).pack(pady=4)
    message.pack()
    if saved.get("mode") == "viewer":
        address.focus_set()
    window.mainloop()
    return choice["mode"]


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
    window.geometry("640x440")
    server_code = os.environ.get("AM_CONNECT_SERVER_CODE", "")
    window.resizable(False, False)
    state = {"remote_url": remote_url, "store_url": store_url}
    status = tk.Label(window, text="", justify="center", wraplength=520)
    tk.Label(window, text="Servidor principal AM-CONNECT", font=("Segoe UI", 16, "bold")).pack(pady=(18, 8))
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
                + (f"Codigo fijo para entrar como visor: {server_code}\n" if server_code else "")
                + "Desde otra computadora entra como visor con ese codigo y tu mismo usuario.\n"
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
        command=lambda: webbrowser.open(panel_url),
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
    def copy_server_code() -> None:
        window.clipboard_clear()
        window.clipboard_append(server_code)
        window.update()

    if server_code:
        tk.Button(buttons, text="Copiar codigo", command=copy_server_code, width=16, height=2).pack(side="left", padx=6)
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


def start_announcing() -> None:
    """Publish this server's address so stores and viewers find it after a restart."""
    if os.getenv("AM_CONNECT_NO_TUNNEL") == "1":
        return
    try:
        server_main = sys.modules.get("main")
        if server_main is None:
            return
        identity = server_main.server_identity
        os.environ["AM_CONNECT_SERVER_CODE"] = identity.code
        _discovery().Announcer(identity, lambda: os.environ.get("PUBLIC_URL", "")).start()
    except Exception as exc:
        write_log(f"No se pudo anunciar la direccion del servidor: {exc}")


def current_panel_build() -> str:
    folder = str(runtime_root() / "client")
    if folder not in sys.path:
        sys.path.append(folder)
    from version import PANEL_BUILD

    return PANEL_BUILD


def is_outdated_panel(base_url: str) -> bool:
    health = _get_json(base_url.rstrip("/") + "/health", 3.0)
    if health.get("status") != "healthy":
        return False
    return health.get("build") != current_panel_build()


def close_outdated_panel(base_url: str) -> bool:
    """Ask before replacing an older AM-CONNECT that is still open."""
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    replace = messagebox.askyesno(
        "AM-CONNECT",
        "Hay otra version de AM-CONNECT abierta en esta PC.\n\n"
        "Quieres cerrarla y abrir esta version? Tus sucursales, usuarios y visores se conservan.",
        parent=root,
    )
    root.destroy()
    if not replace:
        return False
    import subprocess

    port = urlparse(base_url).port
    if os.name != "nt" or not port:
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        output = subprocess.check_output(["netstat", "-ano", "-p", "TCP"], text=True, errors="ignore", creationflags=flags)
        pids = {
            parts[-1]
            for parts in (line.split() for line in output.splitlines())
            if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[2] in {"0.0.0.0:0", "[::]:0"}
        }
        for pid in pids:
            if pid.isdigit() and int(pid) != os.getpid():
                subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, creationflags=flags)
    except (OSError, subprocess.SubprocessError) as exc:
        write_log(f"No se pudo cerrar la version anterior: {exc}")
        return False
    for _ in range(20):
        if not _port_open("127.0.0.1", port):
            return True
        time.sleep(0.5)
    return False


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

    if not headless and "--server" not in sys.argv:
        existing = running_panel_url()
        if existing and is_outdated_panel(existing) and close_outdated_panel(existing):
            existing = ""
        if existing:
            write_log(f"AM-CONNECT ya estaba abierto en {existing}")
            webbrowser.open(existing)
            return
        if try_saved_viewer():
            write_log("Visor reabierto con el codigo guardado.")
            return
        if choose_mode() != "server":
            return

    try:
        if not acquire_instance_lock():
            existing = ""
            for _ in range(30):
                existing = running_panel_url()
                if existing:
                    break
                time.sleep(0.5)
            write_log("AM-CONNECT ya estaba abierto en esta PC.")
            if existing and not headless:
                webbrowser.open(existing)
            return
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
            start_announcing()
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
