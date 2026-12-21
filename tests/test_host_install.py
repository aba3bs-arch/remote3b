import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))

import host_install


def test_sidecar_config_installs_host_settings(tmp_path):
    config = {
        "server_url": "ws://10.4.4.8:8000/ws",
        "device_id": "device_1234",
        "device_token": "token-value",
        "device_name": "ACER PC AM",
    }
    (tmp_path / "host.json").write_text(json.dumps(config), encoding="utf-8")
    loaded = host_install.load_sidecar_config(tmp_path)
    assert loaded["device_id"] == "device_1234"

    env_path = host_install.write_agent_env(loaded, tmp_path)
    text = env_path.read_text(encoding="utf-8")
    assert "SERVER_URL=ws://10.4.4.8:8000/ws" in text
    assert "SERVER_URLS=ws://10.4.4.8:8000/ws" in text
    assert "DEVICE_TOKEN=token-value" in text
    assert "DEVICE_NAME=ACER PC AM" in text


def test_embedded_installer_config_roundtrip(tmp_path):
    import sys

    sys.path.insert(0, str(ROOT / "server"))
    from host_setup import embed_host_config

    config = {
        "server_url": "ws://10.4.4.8:8000/ws",
        "server_urls": ["ws://10.4.4.8:8000/ws", "ws://127.0.0.1:8000/ws"],
        "device_id": "device_1234",
        "device_token": "token-value",
        "device_name": "ACER PC AM",
    }
    installer = tmp_path / "Instalar AM-CONNECT.exe"
    installer.write_bytes(embed_host_config(b"MZ" + b"\x00" * 16, config))
    loaded = host_install.load_embedded_config(installer)
    assert loaded["device_id"] == "device_1234"
    assert loaded["server_urls"][0] == "ws://10.4.4.8:8000/ws"


def test_panel_url_gets_a_scheme():
    assert host_install.normalize_panel_url("10.4.4.8:8000") == "http://10.4.4.8:8000"
    assert host_install.normalize_panel_url("http://10.4.4.8:8000/") == "http://10.4.4.8:8000"
