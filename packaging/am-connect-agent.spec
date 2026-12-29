# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

root = Path(SPECPATH).parent

datas = [
    (str(root / "client"), "client"),
]

hiddenimports = [
    "host_tray",
    "host_update",
    "version",
    "discovery",
    "cryptography",
    "agent",
    "host_install",
    "remote_input",
    "aiohttp",
    "psutil",
    "mss",
    "PIL",
    "dotenv",
    "pynput",
    "pynput.mouse",
    "pynput.keyboard",
    "tkinter",
]

a = Analysis(
    [str(root / "desktop" / "am_connect_agent.py")],
    pathex=[str(root / "client"), str(root / "desktop"), str(root / "server"), str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AM-CONNECT-Agent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
)
