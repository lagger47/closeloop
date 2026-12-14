# PyInstaller spec for CloseLoop — builds a single self-contained executable.
#
#   pip install -e . pyinstaller pywebview
#   pyinstaller --noconfirm packaging/closeloop.spec
#
# Output: dist/CloseLoop (CloseLoop.exe on Windows). A Windows .exe can only be built on
# Windows, a macOS app only on macOS: run this on the operating system you want it for.

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# SPECPATH is the folder holding this spec (packaging/); the entry script is one level up.
ENTRY = os.path.join(os.path.dirname(SPECPATH) or ".", "entry_desktop.py")
ICON = os.path.join(SPECPATH, "icon.ico")
if not os.path.exists(ICON):
    ICON = None

# The web UI (index.html, app.js, styles.css) ships as package data under closeloop/web.
datas = collect_data_files("closeloop", includes=["web/*"])

# Pull in the dynamically-imported server and data-stack modules PyInstaller can't see statically.
hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("closeloop")
    + collect_submodules("openpyxl")
    + ["anyio", "click", "h11"]
)

a = Analysis(
    [ENTRY],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "playwright", "transformers", "torch", "matplotlib"],
    cipher=block_cipher,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="CloseLoop",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    runtime_tmpdir=None,
    console=False,  # no terminal window; the app opens in its own window
    disable_windowed_traceback=False,
    argv_emulation=False,
    icon=ICON,
)
