import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-am-connect")
os.environ.setdefault("USE_SSL", "false")
os.environ["AM_CONNECT_DATA_DIR"] = str(ROOT / "data" / "test-store")

sys.path.insert(0, str(ROOT / "server"))

from fastapi.testclient import TestClient
import main


client = TestClient(main.app)


def _auth_headers():
    username = "tiendaadmin"
    password = "Secure@12345"
    client.post(
        "/api/auth/register",
        params={"username": username, "email": "admin@3b.test", "password": password},
    )
    login = client.post(
        "/api/auth/login",
        params={"username": username, "password": password},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_store_url_replaces_loopback_public_url(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "http://127.0.0.1:8000")
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setattr(main, "detect_lan_ip", lambda: "10.4.4.8")
    assert main._public_base_url(None) == "http://10.4.4.8:8000"
    assert main._ws_base_url(None) == "ws://10.4.4.8:8000/ws"


def test_connect_info():
    info = client.get("/api/connect-info")
    assert info.status_code == 200
    body = info.json()
    assert body["store_url"].startswith("http")
    assert body["ws_url"].startswith("ws")


def test_public_url_is_used_for_stores_on_any_network(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://panel.example.trycloudflare.com")
    monkeypatch.setenv("PORT", "8000")
    monkeypatch.setattr(main, "list_lan_ips", lambda: ["10.4.4.8"])
    assert main._public_base_url(None) == "https://panel.example.trycloudflare.com"
    assert main._ws_base_url(None) == "wss://panel.example.trycloudflare.com/ws"
    urls = main._store_ws_urls(None)
    assert urls[0] == "wss://panel.example.trycloudflare.com/ws"
    assert "ws://10.4.4.8:8000/ws" in urls
    info = client.get("/api/connect-info")
    assert info.status_code == 200
    body = info.json()
    assert body["remote_ready"] is True
    assert body["public_url"] == "https://panel.example.trycloudflare.com"
    assert body["ws_url"] == "wss://panel.example.trycloudflare.com/ws"


def test_connect_info_marks_a_public_https_request_as_remote(monkeypatch):
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    public_client = TestClient(main.app, base_url="https://tiendas.example.trycloudflare.com")
    response = public_client.get("/api/connect-info")
    assert response.status_code == 200
    body = response.json()
    assert body["remote_ready"] is True
    assert body["public_url"] == "https://tiendas.example.trycloudflare.com"


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_dashboard_and_session_pages():
    home = client.get("/")
    assert home.status_code == 200
    assert "AM-CONNECT" in home.text
    assert "Always-ON" in home.text
    assert "Connect" in home.text
    assert "Computadoras" in home.text

    downloads = client.get("/api/downloads")
    assert downloads.status_code == 200
    assert "agent_exe" in downloads.json()

    session = client.get("/session")
    assert session.status_code == 200
    assert "Sesion remota" in session.text
    assert "keyboardToggleButton" in session.text


def test_register_store_computer_and_installer():
    headers = _auth_headers()
    created = client.post(
        "/api/devices/register",
        params={"device_name": "3B7 Del Valle", "os": "Windows"},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    device_id = created.json()["device_id"]
    assert created.json()["install_code"]

    listing = client.get("/api/devices", headers=headers)
    assert listing.status_code == 200
    names = [item["device_name"] for item in listing.json()["devices"]]
    assert "3B7 Del Valle" in names

    installer = client.get(f"/api/devices/{device_id}/installer", headers=headers)
    assert installer.status_code == 200, installer.text
    payload = installer.json()
    assert "Invoke-WebRequest" in payload["command"]
    assert payload["script_url"].endswith(payload["install_code"]) or "code=" in payload["script_url"]

    script = client.get(f"/install/windows.ps1?code={payload['install_code']}")
    assert script.status_code == 200
    assert "AM-CONNECT Always-ON" in script.text
    assert device_id in script.text
    assert "AM-CONNECT-Agent.exe" in script.text

    agent = client.get("/install/agent.py")
    assert agent.status_code == 200
    assert b"RemoteAgent" in agent.content

    mapper = client.get("/install/remote_input.py")
    assert mapper.status_code == 200
    assert b"def resolve_key" in mapper.content
    assert "remote_input.py" in script.text

    setup = client.get(f"/api/devices/{device_id}/host-setup", headers=headers)
    assert setup.status_code == 404
    assert "Windows" in setup.json()["message"]

    host = client.get(f"/install/host-config?code={payload['install_code']}")
    assert host.status_code == 200
    body = host.json()
    assert body["device_id"] == device_id
    assert body["device_token"]
    assert body["server_url"].startswith("ws")
    assert body["server_urls"]
    assert body["server_url"] == body["server_urls"][0]


def test_host_setup_package_contains_the_windows_installer(tmp_path, monkeypatch):
    from host_setup import read_embedded_host_config

    agent = tmp_path / "AM-CONNECT-Agent.exe"
    agent.write_bytes(b"MZ" + b"\x00" * 32)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.setattr(main, "windows_agent_exe", lambda: agent)
    monkeypatch.setattr(main, "detect_lan_ip", lambda: "10.4.4.8")
    monkeypatch.setattr(main, "list_lan_ips", lambda: ["10.4.4.8"])
    headers = _auth_headers()
    created = client.post(
        "/api/devices/register",
        params={"device_name": "ACER PC AM", "os": "Windows"},
        headers=headers,
    )
    device_id = created.json()["device_id"]
    response = client.get(f"/api/devices/{device_id}/host-setup", headers=headers)
    assert response.status_code == 200, response.text
    assert "octet-stream" in response.headers["content-type"]
    assert "Instalar-AM-CONNECT-ACER-PC-AM.exe" in response.headers["content-disposition"]
    assert response.content.startswith(b"MZ")
    config = read_embedded_host_config(response.content)
    assert config["device_id"] == device_id
    assert config["device_token"]
    assert config["server_url"].startswith("ws://")
    assert "127.0.0.1" not in config["server_url"]
    assert any(url.startswith("ws://10.4.4.8:") for url in config["server_urls"])


def test_host_setup_uses_the_public_address(tmp_path, monkeypatch):
    from host_setup import read_embedded_host_config

    agent = tmp_path / "AM-CONNECT-Agent.exe"
    agent.write_bytes(b"MZ" + b"\x00" * 32)
    monkeypatch.setenv("PUBLIC_URL", "https://tiendas.example.trycloudflare.com")
    monkeypatch.setenv("PORT", "8000")
    monkeypatch.setattr(main, "windows_agent_exe", lambda: agent)
    monkeypatch.setattr(main, "list_lan_ips", lambda: ["10.4.4.8"])
    headers = _auth_headers()
    created = client.post(
        "/api/devices/register",
        params={"device_name": "ACER PC AM", "os": "Windows"},
        headers=headers,
    )
    device_id = created.json()["device_id"]
    response = client.get(f"/api/devices/{device_id}/host-setup", headers=headers)
    assert response.status_code == 200, response.text
    config = read_embedded_host_config(response.content)
    assert config["server_url"] == "wss://tiendas.example.trycloudflare.com/ws"
    assert config["server_urls"][0] == "wss://tiendas.example.trycloudflare.com/ws"
    assert "ws://10.4.4.8:8000/ws" in config["server_urls"]


def test_download_rejects_a_linux_binary(monkeypatch):
    monkeypatch.setattr(main, "windows_agent_exe", lambda: None)
    response = client.get("/download/agent.exe")
    assert response.status_code == 404
    assert "Windows" in response.json()["message"]


def test_input_event_is_forwarded(monkeypatch):
    headers = _auth_headers()
    created = client.post(
        "/api/devices/register",
        params={"device_name": "3B Control", "os": "Windows"},
        headers=headers,
    )
    device_id = created.json()["device_id"]
    sent = {}

    async def fake_send(target, message):
        sent["device_id"] = target
        sent["message"] = message
        return True

    monkeypatch.setitem(main.connection_manager.active_connections, device_id, object())
    monkeypatch.setattr(main.connection_manager, "send_to", fake_send)

    response = client.post(
        f"/api/devices/{device_id}/input",
        headers={**headers, "Content-Type": "application/json"},
        json={"event": "key_down", "key": "ArrowLeft", "code": "ArrowLeft", "ctrl": True},
    )
    assert response.status_code == 200, response.text
    assert sent["device_id"] == device_id
    assert sent["message"]["event"] == "key_down"
    assert sent["message"]["code"] == "ArrowLeft"
    assert sent["message"]["ctrl"] is True


def test_expired_session_asks_to_login_again():
    from datetime import datetime, timedelta, timezone
    import jwt

    expired = jwt.encode(
        {
            "sub": "expired-user",
            "type": "access",
            "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
            "iat": datetime.now(timezone.utc) - timedelta(hours=13),
        },
        os.environ["SECRET_KEY"],
        algorithm="HS256",
    )
    response = client.post(
        "/api/devices/register",
        params={"device_name": "ACER PC AM", "os": "Windows"},
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert response.status_code == 401
    assert "sesion expiro" in response.json()["message"].lower()


def test_refresh_token_registers_store_computer():
    headers = _auth_headers()
    login = client.post(
        "/api/auth/login",
        json={"username": "tiendaadmin", "password": "Secure@12345"},
    )
    assert login.status_code == 200, login.text
    refresh_token = login.json()["refresh_token"]
    refreshed = client.post("/api/auth/refresh", params={"refresh_token": refresh_token})
    assert refreshed.status_code == 200, refreshed.text
    headers = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
    created = client.post(
        "/api/devices/register",
        params={"device_name": "ACER PC AM", "os": "Windows"},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    installer = client.get(
        f"/api/devices/{created.json()['device_id']}/installer",
        headers=headers,
    )
    assert installer.status_code == 200, installer.text
    assert "Invoke-WebRequest" in installer.json()["command"]


def test_offline_screenshot_returns_503():
    headers = _auth_headers()
    created = client.post(
        "/api/devices/register",
        params={"device_name": "3B6 Soli", "os": "Windows"},
        headers=headers,
    )
    device_id = created.json()["device_id"]
    response = client.post(f"/api/devices/{device_id}/screenshot", headers=headers)
    assert response.status_code == 503


def test_branches_survive_a_new_login_and_a_restart():
    from store import AppStore

    headers = _auth_headers()
    created = client.post(
        "/api/devices/register",
        params={"device_name": "Sucursal Persistente", "os": "Windows"},
        headers=headers,
    )
    device_id = created.json()["device_id"]

    again = client.post("/api/auth/login", params={"username": " TiendaAdmin ", "password": "Secure@12345"})
    assert again.status_code == 200, again.text
    new_headers = {"Authorization": f"Bearer {again.json()['access_token']}"}

    main.connected_devices.clear()
    listing = client.get("/api/devices", headers=new_headers)
    assert device_id in [item["device_id"] for item in listing.json()["devices"]]

    restarted = AppStore(main.app_store.path)
    assert restarted.devices()[device_id]["device_name"] == "Sucursal Persistente"


def test_duplicate_user_with_other_case_is_rejected():
    headers = _auth_headers()
    response = client.post(
        "/api/viewers",
        json={"username": "TIENDAADMIN", "email": "otro@3b.test", "password": "Secure@12345"},
        headers=headers,
    )
    assert response.status_code == 400


def test_token_for_unknown_user_asks_to_login_again():
    token = main.security_manager.create_access_token("missing-user")
    response = client.post(
        "/api/devices/register",
        params={"device_name": "Huerfana", "os": "Windows"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
    assert response.json()["message"] == "Invalid token"


def test_panel_has_no_sample_branches():
    script = client.get("/assets/app.js")
    assert script.status_code == 200
    assert "sampleDevices" not in script.text
    assert script.headers["cache-control"] == "no-cache"


def test_old_connection_does_not_drop_the_new_one():
    manager = main.ConnectionManager()
    old, new = object(), object()
    manager.active_connections["device_x"] = new
    assert manager.disconnect("device_x", old) is False
    assert manager.active_connections["device_x"] is new
    assert manager.disconnect("device_x", new) is True


def test_server_code_is_shared_with_hosts():
    code = client.get("/api/connect-info").json()["server_code"]
    assert main.discovery.decode_code(code)
    headers = _auth_headers()
    device = client.post("/api/devices/register", params={"device_name": "3B9", "os": "Windows"}, headers=headers).json()
    config = client.get("/install/host-config", params={"code": device["install_code"]}).json()
    assert config["server_code"] == code
    script = client.get("/install/windows.ps1", params={"code": device["install_code"]}).text
    assert f"SERVER_CODE={code}" in script


def test_host_can_download_its_own_update(tmp_path, monkeypatch):
    agent = tmp_path / "AM-CONNECT-Agent.exe"
    agent.write_bytes(b"MZ" + b"\x00" * 1_000_100)
    monkeypatch.setattr(main, "windows_agent_exe", lambda: agent)
    headers = _auth_headers()
    device = client.post("/api/devices/register", params={"device_name": "3B4", "os": "Windows"}, headers=headers).json()
    device_headers = {"Authorization": f"Bearer {device['device_token']}"}
    offer = client.get("/api/host/update", headers=device_headers)
    assert offer.status_code == 200
    assert offer.json()["build"] == main.HOST_BUILD
    package = client.get("/api/host/update/download", headers=device_headers)
    import hashlib
    assert hashlib.sha256(package.content).hexdigest() == offer.json()["sha256"]
    assert client.get("/api/host/update", headers=headers).status_code == 403


def test_login_accepts_json_and_keeps_query_login():
    _auth_headers()
    json_login = client.post(
        "/api/auth/login",
        json={"username": "tiendaadmin", "password": "Secure@12345"},
    )
    query_login = client.post(
        "/api/auth/login",
        params={"username": "tiendaadmin", "password": "Secure@12345"},
    )
    assert json_login.status_code == 200, json_login.text
    assert query_login.status_code == 200, query_login.text
    assert json_login.json()["user"]["role"] == "admin"
    bad = client.post("/api/auth/login", json={"username": "tiendaadmin", "password": "nope"})
    assert bad.status_code == 401
    assert "incorrectos" in bad.json()["message"].lower()


def test_admin_creates_viewer_who_can_see_and_open_stores():
    import secrets

    headers = _auth_headers()
    created = client.post(
        "/api/devices/register",
        params={"device_name": "3B Visor", "os": "Windows"},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    device_id = created.json()["device_id"]

    closed = client.post(
        "/api/auth/register",
        json={"username": "otro", "email": "otro@3b.test", "password": "Secure@12345"},
    )
    assert closed.status_code == 403

    suffix = secrets.token_hex(3)
    username = f"visor{suffix}"
    viewer = client.post(
        "/api/viewers",
        json={"username": username, "email": f"{username}@3b.test", "password": "Secure@12345"},
        headers=headers,
    )
    assert viewer.status_code == 200, viewer.text
    assert viewer.json()["viewer"]["role"] == "viewer"

    login = client.post("/api/auth/login", json={"username": username, "password": "Secure@12345"})
    assert login.status_code == 200, login.text
    viewer_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    listing = client.get("/api/devices", headers=viewer_headers)
    assert listing.status_code == 200
    assert device_id in [item["device_id"] for item in listing.json()["devices"]]
    access = client.post(f"/api/devices/{device_id}/access", headers=viewer_headers)
    assert access.status_code == 200, access.text
    blocked = client.post(
        "/api/devices/register",
        params={"device_name": "No debe", "os": "Windows"},
        headers=viewer_headers,
    )
    assert blocked.status_code == 403
    installer = client.get(f"/api/devices/{device_id}/installer", headers=viewer_headers)
    assert installer.status_code == 403
    me = client.get("/api/me", headers=viewer_headers)
    assert me.json()["user"]["role"] == "viewer"
