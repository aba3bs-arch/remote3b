import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))

import am_connect_agent


def test_missing_token_message_tells_the_store_to_use_the_installer():
    text = am_connect_agent.MISSING_TOKEN_MESSAGE
    assert "doble clic" in text
    assert "Agregar equipo" in text
    assert "PowerShell" in text
