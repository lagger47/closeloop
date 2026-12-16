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

def safe_submodules(pkg):
    """collect_submodules for an optional package, tolerant of it being absent on the build host."""
    try:
        return collect_submodules(pkg)
    except Exception:
        return []


def safe_datas(pkg, **kw):
    try:
        return collect_data_files(pkg, **kw)
    except Exception:
        return []


# The web UI ships as package data under closeloop/web: the React app prebuilt into web/ui (no Node
# needed to build the exe) and the classic page (index.html, app.js, styles.css) at /classic.
datas = collect_data_files("closeloop", includes=["web/*", "web/ui/*", "web/ui/assets/*"])
# pywebview loads its GUI backend (EdgeChromium/WinForms on Windows, Cocoa on macOS, GTK/Qt on Linux)
# dynamically at runtime, so its data files and backend submodules must be collected explicitly —
# without this the frozen exe can't open its native window and silently falls back to a browser.
datas += safe_datas("webview")

# Pull in the dynamically-imported server, data-stack and native-window modules PyInstaller can't
# see statically. The backend submodules (and pythonnet's clr/clr_loader, needed by the Windows
# EdgeChromium backend) are collected best-effort so the build still works on a host missing some.
hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("closeloop")
    + collect_submodules("openpyxl")
    + safe_submodules("webview")
    + safe_submodules("clr_loader")
    + safe_submodules("proxy_tools")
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
