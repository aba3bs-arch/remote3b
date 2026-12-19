import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))

import am_connect_agent


def test_missing_token_message_tells_the_store_to_use_the_installer():
    text = am_connect_agent.SETUP_MESSAGE
    assert "Instalar AM-CONNECT.exe" in text
    assert "instalador" in text
