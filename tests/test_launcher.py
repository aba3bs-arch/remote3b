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


def test_failure_message_includes_the_log_path():
    text = launcher._failure_message([RuntimeError("puerto bloqueado")])
    assert "puerto bloqueado" in text
    assert str(launcher.log_path()) in text
