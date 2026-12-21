import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))

import public_tunnel


def test_parse_tunnel_url_reads_the_cloudflare_address():
    text = "INF |  https://stores-panel.trycloudflare.com  |"
    assert public_tunnel.parse_tunnel_url(text) == "https://stores-panel.trycloudflare.com"


def test_parse_tunnel_url_ignores_unrelated_logs():
    assert public_tunnel.parse_tunnel_url("starting tunnel") == ""


def test_parse_tunnel_url_reads_the_fallback_address():
    text = (
        "custom domains at https://admin.localhost.run/\n"
        "store-panel.lhr.life tunneled with tls termination, https://store-panel.lhr.life"
    )
    assert public_tunnel.parse_tunnel_url(text) == "https://store-panel.lhr.life"


def test_public_tunnel_starts_without_a_console_and_can_stop(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    binary = tmp_path / "cloudflared"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(public_tunnel, "ensure_cloudflared", lambda: binary)

    class FakeStdout:
        def __iter__(self):
            yield "INF |  https://anywhere.trycloudflare.com  |\n"

    class FakeProcess:
        def __init__(self):
            self.stdout = FakeStdout()
            self.stopped = False

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout=None):
            self.stopped = True
            return 0

        def kill(self):
            self.stopped = True

    monkeypatch.setattr(public_tunnel.subprocess, "Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(public_tunnel, "public_url_ready", lambda url, timeout=8.0: True)
    url = public_tunnel.start_public_tunnel(8000, timeout=2)
    assert url == "https://anywhere.trycloudflare.com"
    assert public_tunnel.public_url_path().read_text(encoding="utf-8") == url
    public_tunnel.stop_public_tunnel()
