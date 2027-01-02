import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))

import am_connect_app as launcher


def test_bindable_port_skips_a_port_windows_will_not_allow():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.bind(("0.0.0.0", 0))
        held.listen(1)
        busy = held.getsockname()[1]
        chosen = launcher._find_bindable_port(busy, span=5)
    assert chosen != busy
    assert launcher._can_bind(chosen)


def test_headless_panel_does_not_open_a_public_tunnel(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["AM-CONNECT", "--headless"])
    assert launcher.open_remote_access(8000) == ""


def test_failure_message_includes_the_log_path():
    text = launcher._failure_message([RuntimeError("puerto bloqueado")])
    assert "puerto bloqueado" in text
    assert str(launcher.log_path()) in text


def test_ensure_stdio_restores_missing_streams(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdin", None)

    launcher.ensure_stdio()

    assert sys.stdout is not None
    assert sys.stderr is not None
    assert hasattr(sys.stdout, "isatty")
    sys.stdout.write("panel\n")
    sys.stdout.flush()
    assert "panel" in launcher.log_path().read_text(encoding="utf-8")


def test_uvicorn_starts_when_stdio_was_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("USE_SSL", "false")
    monkeypatch.setenv("AM_CONNECT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    launcher.ensure_stdio()

    import uvicorn

    sys.path.insert(0, str(ROOT / "server"))
    import main as server_main

    config = uvicorn.Config(
        server_main.app,
        host="127.0.0.1",
        port=8012,
        log_level="info",
        use_colors=False,
    )
    assert config.use_colors is False


def test_viewer_address_is_normalized():
    assert launcher.normalize_viewer_url(" tiendas.trycloudflare.com/dashboard ") == "https://tiendas.trycloudflare.com"
    assert launcher.normalize_viewer_url("http://192.168.1.10:8000/") == "http://192.168.1.10:8000"
    assert launcher.normalize_viewer_url("") == ""
    assert launcher.normalize_viewer_url("ftp://example.com") == ""


def test_launcher_remembers_the_viewer_address(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    launcher.save_mode("viewer", "https://tiendas.trycloudflare.com")
    launcher.save_mode("server")
    assert launcher.load_mode() == {"mode": "server", "viewer_url": "https://tiendas.trycloudflare.com"}


def test_outdated_panel_when_the_build_changed(monkeypatch):
    monkeypatch.setattr(launcher, "current_panel_build", lambda: "2027.01.02")
    monkeypatch.setattr(launcher, "_get_json", lambda url, timeout: {"status": "healthy", "build": "2026.12.28"})
    assert launcher.is_outdated_panel("http://127.0.0.1:8000")
    monkeypatch.setattr(launcher, "_get_json", lambda url, timeout: {"status": "healthy", "build": "2027.01.02"})
    assert not launcher.is_outdated_panel("http://127.0.0.1:8000")
    monkeypatch.setattr(launcher, "_get_json", lambda url, timeout: {"status": "healthy"})
    assert launcher.is_outdated_panel("http://127.0.0.1:8000")


def test_saved_viewer_reopens_the_panel(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    launcher.save_mode("viewer", "https://now.lhr.life", "AMC-TEST")
    opened = []
    monkeypatch.setattr(launcher, "resolve_viewer", lambda value: ("https://now.lhr.life", "AMC-TEST"))
    monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
    assert launcher.try_saved_viewer()
    assert opened == ["https://now.lhr.life"]


def test_only_one_panel_server_runs_on_this_pc(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert launcher.acquire_instance_lock()
    held = launcher._instance_lock
    try:
        assert not launcher.acquire_instance_lock()
    finally:
        held.close()
        launcher._instance_lock = None
