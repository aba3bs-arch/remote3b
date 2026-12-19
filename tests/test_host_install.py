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
    assert "DEVICE_TOKEN=token-value" in text
    assert "DEVICE_NAME=ACER PC AM" in text


def test_panel_url_gets_a_scheme():
    assert host_install.normalize_panel_url("10.4.4.8:8000") == "http://10.4.4.8:8000"
    assert host_install.normalize_panel_url("http://10.4.4.8:8000/") == "http://10.4.4.8:8000"
