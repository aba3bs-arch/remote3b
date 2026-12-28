import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from store import AppStore


def test_stale_process_does_not_drop_saved_branches(tmp_path):
    path = tmp_path / "am_connect.json"
    first = AppStore(path)
    second = AppStore(path)
    first.devices()["device_a"] = {"device_name": "A", "user_id": "u1"}
    first.save()
    second.devices()["device_b"] = {"device_name": "B", "user_id": "u1"}
    second.save()
    assert set(AppStore(path).devices()) == {"device_a", "device_b"}


def test_damaged_store_is_restored_from_backup(tmp_path):
    path = tmp_path / "am_connect.json"
    store = AppStore(path)
    store.devices()["device_a"] = {"device_name": "A", "user_id": "u1"}
    store.save()
    path.write_text("{broken", encoding="utf-8")

    restored = AppStore(path)
    assert "device_a" in restored.devices()
    assert list(tmp_path.glob("am_connect.json.damaged-*"))
