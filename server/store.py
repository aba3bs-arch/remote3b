#!/usr/bin/env python3
"""JSON persistence for AM-CONNECT users, devices, and install codes."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from threading import Lock
from typing import Any, Dict, Optional


_SECTIONS = ("users", "devices", "install_codes")


def _read_store(path: Path) -> Optional[Dict[str, Any]]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict):
        return None
    return loaded


class AppStore:
    """Small file-backed store so store computers survive server restarts."""

    def __init__(self, path: Path):
        self.path = path
        self.backup_path = path.with_name(path.name + ".backup")
        self.lock = Lock()
        self.data: Dict[str, Any] = {section: {} for section in _SECTIONS}
        self.load()

    def load(self) -> None:
        loaded = _read_store(self.path) if self.path.exists() else None
        if loaded is None:
            if self.path.exists():
                # Keep the unreadable file instead of overwriting it on the next save.
                damaged = self.path.with_name(f"{self.path.name}.damaged-{int(time.time())}")
                try:
                    shutil.copy2(self.path, damaged)
                except OSError:
                    pass
            loaded = _read_store(self.backup_path) if self.backup_path.exists() else None
        if loaded is None:
            return
        with self.lock:
            for section in _SECTIONS:
                values = loaded.get(section) or {}
                self.data[section] = values if isinstance(values, dict) else {}

    def _merge_disk_records(self) -> None:
        """Keep records another panel process saved to the same file."""
        if not self.path.exists():
            return
        on_disk = _read_store(self.path)
        if on_disk is None:
            return
        for section in _SECTIONS:
            saved = on_disk.get(section)
            if not isinstance(saved, dict):
                continue
            current = self.data[section]
            for key, value in saved.items():
                if key not in current and isinstance(value, dict):
                    current[key] = value

    def sync(self) -> None:
        with self.lock:
            self._merge_disk_records()

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._merge_disk_records()
            tmp_path = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            with tmp_path.open("w", encoding="utf-8") as handle:
                json.dump(self.data, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(5):
                try:
                    tmp_path.replace(self.path)
                    break
                except PermissionError:
                    # Windows antivirus or indexing can hold the file briefly.
                    if attempt == 4:
                        raise
                    time.sleep(0.1)
            try:
                shutil.copy2(self.path, self.backup_path)
            except OSError:
                pass

    def users(self) -> Dict[str, Any]:
        return self.data["users"]

    def devices(self) -> Dict[str, Any]:
        return self.data["devices"]

    def install_codes(self) -> Dict[str, Any]:
        return self.data["install_codes"]
