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
