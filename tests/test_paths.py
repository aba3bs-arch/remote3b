import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import paths


def test_agent_search_finds_the_file_next_to_the_panel(monkeypatch, tmp_path):
    panel_dir = tmp_path / "panel"
    panel_dir.mkdir()
    agent = panel_dir / "AM-CONNECT-Agent.exe"
    agent.write_bytes(b"agent")

    monkeypatch.setattr(paths, "executable_dir", lambda: panel_dir)
    monkeypatch.setattr(paths, "runtime_root", lambda: tmp_path / "missing")
    monkeypatch.chdir(tmp_path)

    found = [item for item in paths.agent_exe_candidates() if item.exists()]
    assert found[0] == agent


def test_agent_search_finds_the_bundled_runtime_copy(monkeypatch, tmp_path):
    runtime = tmp_path / "mei"
    runtime.mkdir()
    agent = runtime / "AM-CONNECT-Agent.exe"
    agent.write_bytes(b"bundled")

    monkeypatch.setattr(paths, "executable_dir", lambda: tmp_path / "empty")
    monkeypatch.setattr(paths, "runtime_root", lambda: runtime)
    monkeypatch.chdir(tmp_path)

    found = [item for item in paths.agent_exe_candidates() if item.exists()]
    assert found[0] == agent


def test_lan_ip_list_includes_detected_address():
    found = paths.list_lan_ips()
    detected = paths.detect_lan_ip()
    if detected:
        assert detected in found
        assert not detected.startswith("127.")


def test_windows_agent_skips_a_linux_binary_named_exe(monkeypatch, tmp_path):
    linux_binary = tmp_path / "AM-CONNECT-Agent.exe"
    linux_binary.write_bytes(b"\x7fELF" + b"\x00" * 8)
    windows_binary = tmp_path / "windows" / "AM-CONNECT-Agent.exe"
    windows_binary.parent.mkdir()
    windows_binary.write_bytes(b"MZ" + b"\x00" * 8)

    monkeypatch.setattr(paths, "agent_exe_candidates", lambda: [linux_binary, windows_binary])
    assert paths.is_windows_executable(linux_binary) is False
    assert paths.windows_agent_exe() == windows_binary
