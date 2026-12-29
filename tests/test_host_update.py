import hashlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))
sys.path.insert(0, str(ROOT / "server"))

import host_tray
import host_update
from host_setup import embed_host_config


def test_tray_icon_is_a_monitor_with_transparency():
    pixels = host_tray.icon_pixels()
    assert len(pixels) == host_tray.ICON_SIZE ** 2 * 4
    assert pixels[3] == 0
    center = (host_tray.ICON_SIZE // 2 * host_tray.ICON_SIZE + host_tray.ICON_SIZE // 2) * 4
    assert pixels[center + 3] == 255


def test_panel_addresses_come_from_the_saved_connection():
    env = {"API_URL": "https://now.lhr.life/", "SERVER_URL": "wss://now.lhr.life/ws", "SERVER_URLS": "wss://now.lhr.life/ws,ws://10.0.0.2:8000/ws"}
    assert host_update.panel_bases(env) == ["https://now.lhr.life", "http://10.0.0.2:8000"]


def test_watchdog_only_starts_the_host_when_it_is_closed():
    script = host_update.watchdog_script(Path("C:/Users/o'neil/AM-CONNECT/agent/AM-CONNECT-Agent.exe"))
    assert "o''neil" in script
    assert "if (-not $running)" in script


def test_host_downloads_a_new_build_and_skips_the_same_one(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    config = {"server_url": "wss://x/ws", "device_id": "device_1", "device_token": "t"}
    package = embed_host_config(b"MZ" + b"\x00" * 1_000_000, config)
    state = {"build": "2026.12.29", "token": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["token"] = self.headers.get("Authorization")
            if self.path == "/api/host/update":
                body = f'{{"build": "{state["build"]}", "sha256": "{hashlib.sha256(package).hexdigest()}", "panel_url": ""}}'.encode()
            elif self.path == "/api/host/update/download":
                body = package
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        env = {"DEVICE_TOKEN": "device-token", "API_URL": f"http://127.0.0.1:{server.server_port}"}
        assert host_update.check_for_update(env, "2026.12.29") is None
        state["build"] = "2027.01.01"
        downloaded = host_update.check_for_update(env, "2026.12.29")
    finally:
        server.shutdown()
    assert downloaded is not None and downloaded.read_bytes() == package
    assert state["token"] == "Bearer device-token"


def test_damaged_downloads_are_rejected():
    package = embed_host_config(b"MZ" + b"\x00" * 1_000_000, {"server_url": "w", "device_id": "d", "device_token": "t"})
    digest = hashlib.sha256(package).hexdigest()
    assert host_update.valid_update(package, digest)
    assert not host_update.valid_update(package[:-1], digest)
    assert not host_update.valid_update(b"MZ" + b"\x00" * 1_000_000, hashlib.sha256(b"MZ" + b"\x00" * 1_000_000).hexdigest())
