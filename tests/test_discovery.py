import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(ROOT / "desktop"))

import discovery
import host_install
import public_tunnel
import am_connect_app as launcher


def _identity():
    return discovery.ServerIdentity(os.urandom(32))


def test_server_code_survives_a_restart(tmp_path):
    first = discovery.ServerIdentity.load(tmp_path)
    second = discovery.ServerIdentity.load(tmp_path)
    assert first.code == second.code
    assert discovery.decode_code(first.code.lower()) == first.public_key
    assert discovery.decode_code("https://panel.trycloudflare.com") is None


def test_only_addresses_signed_by_this_server_are_accepted():
    server, other = _identity(), _identity()
    payload = server.announce("https://panel.trycloudflare.com")
    assert discovery.verify_announcement(server.public_key, payload)[0] == "https://panel.trycloudflare.com"
    assert discovery.verify_announcement(other.public_key, payload) is None
    forged = json.loads(payload)
    forged["u"] = "https://elsewhere.trycloudflare.com"
    assert discovery.verify_announcement(server.public_key, json.dumps(forged).encode()) is None
    old = server.announce("https://panel.trycloudflare.com", int(time.time()) - discovery.MAX_AGE_SECONDS - 10)
    assert discovery.verify_announcement(server.public_key, old) is None
    assert discovery.verify_announcement(server.public_key, server.announce("http://panel.example")) is None


def test_find_address_uses_the_newest_announcement(monkeypatch):
    server = _identity()
    now = int(time.time())
    monkeypatch.setattr(discovery, "_ntfy_fetch", lambda topic, timeout: [server.announce("https://old.lhr.life", now - 60)])
    monkeypatch.setattr(discovery, "_mqtt_fetch", lambda host, port, topic, timeout: [server.announce("https://new.lhr.life", now)])
    assert discovery.find_address(server.code) == "https://new.lhr.life"
    assert discovery.websocket_address("https://new.lhr.life") == "wss://new.lhr.life/ws"


def test_announcer_republishes_when_the_address_changes(monkeypatch):
    sent = []
    monkeypatch.setattr(discovery, "publish_address", lambda identity, url: sent.append(url) or 1)
    current = {"url": "https://one.lhr.life"}
    announcer = discovery.Announcer(_identity(), lambda: current["url"])
    assert announcer.tick(1000)
    assert not announcer.tick(1010)
    current["url"] = "https://two.lhr.life"
    assert announcer.tick(1020)
    assert sent == ["https://one.lhr.life", "https://two.lhr.life"]


def test_store_host_finds_the_new_address(monkeypatch, tmp_path):
    import agent

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("SERVER_CODE", _identity().code)
    monkeypatch.setenv("SERVER_URLS", "wss://old.lhr.life/ws,ws://10.0.0.2:8000/ws")
    monkeypatch.setattr(agent.RemoteAgent, "_init_input", lambda self: None)
    monkeypatch.setattr(discovery, "find_address", lambda code: "https://new.lhr.life")
    attempts = []

    class Socket:
        closed = False

        async def send_json(self, data):
            pass

    class Session:
        closed = False

        async def ws_connect(self, url, heartbeat=None):
            attempts.append(url.split("/device_")[0])
            if not url.startswith("wss://new.lhr.life/ws"):
                raise OSError("down")
            return Socket()

        async def close(self):
            pass

    monkeypatch.setattr(agent.aiohttp, "ClientSession", lambda connector=None: Session())
    monkeypatch.setattr(agent.aiohttp, "TCPConnector", lambda ssl=None: None)
    host = agent.RemoteAgent("wss://old.lhr.life/ws", "device_1", "3B6", "token")
    assert asyncio.run(host.connect())
    assert attempts == ["wss://old.lhr.life/ws", "wss://new.lhr.life/ws"]
    assert agent.load_last_server("device_1") == "wss://new.lhr.life/ws"


def test_installer_keeps_the_server_code(tmp_path):
    config = {"server_url": "wss://a.lhr.life/ws", "device_id": "d", "device_token": "t", "server_code": "AMC-XYZ", "api_url": "https://a.lhr.life"}
    text = host_install.write_agent_env(config, tmp_path).read_text(encoding="utf-8")
    assert "SERVER_CODE=AMC-XYZ" in text
    assert "API_URL=https://a.lhr.life" in text


def test_reinstall_closes_the_running_host(monkeypatch, tmp_path):
    source, target = tmp_path / "new.exe", tmp_path / "agent" / "AM-CONNECT-Agent.exe"
    source.write_bytes(b"MZ")
    stopped = []
    monkeypatch.setattr(host_install, "stop_installed_host", stopped.append)
    host_install.copy_installer_exe(source, target)
    assert stopped == [target]
    assert target.read_bytes() == b"MZ"


def test_viewer_finds_the_server_by_its_fixed_code(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    code = _identity().code
    monkeypatch.setattr(discovery, "find_address", lambda value: "https://now.lhr.life")
    monkeypatch.setattr(launcher, "is_panel_running", lambda url, timeout=3.0: url == "https://now.lhr.life")
    assert launcher.resolve_viewer(code) == ("https://now.lhr.life", code)
    launcher.save_mode("viewer", "https://now.lhr.life", code)
    launcher.save_mode("server")
    assert launcher.load_mode()["viewer_code"] == code


def test_one_slow_check_keeps_the_same_address(monkeypatch):
    monkeypatch.setattr(public_tunnel, "_public_url", "https://same.lhr.life")
    monkeypatch.setattr(public_tunnel, "_latest", {"url": "https://same.lhr.life"})
    monkeypatch.setattr(public_tunnel, "_failures", 0)
    monkeypatch.setattr(public_tunnel, "tunnel_process_running", lambda: True)
    monkeypatch.setattr(public_tunnel, "public_url_ready", lambda url, timeout=8.0: False)
    monkeypatch.setattr(public_tunnel, "start_public_tunnel", lambda port: "https://next.lhr.life")
    assert public_tunnel.ensure_public_tunnel(8000) == "https://same.lhr.life"
    assert public_tunnel.ensure_public_tunnel(8000) == "https://same.lhr.life"
    assert public_tunnel.ensure_public_tunnel(8000) == "https://next.lhr.life"
