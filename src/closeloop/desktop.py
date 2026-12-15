"""Desktop launcher: run CloseLoop in its own native window, with no browser and no terminal.

This is what the packaged ``CloseLoop.exe`` runs. It starts the local server in a background
thread (bound to 127.0.0.1 on a free port, so nothing is exposed on the network), keeps all data
in a per-user folder, and opens a native desktop window pointed at it. If the native-window
library is missing it falls back to the default browser, and ``CLOSELOOP_NO_WINDOW=1`` runs
headless (used by the tests and the build check).
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path

APP_NAME = "CloseLoop"
WINDOW_W, WINDOW_H = 1440, 940


def data_dir() -> Path:
    """A stable, writable per-user folder for the database and sample files."""
    override = os.environ.get("CLOSELOOP_HOME")
    if override:
        base: Path = Path(override)
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_until_up(port: int, timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _ensure_samples(folder: Path) -> None:
    if folder.exists():
        return
    try:
        from .sample_data import write_all_samples

        write_all_samples(folder)
    except Exception:  # samples are a convenience; never block startup on them
        pass


def _idle(alive) -> None:
    try:
        while alive():
            time.sleep(0.4)
    except KeyboardInterrupt:
        pass


def _ensure_std_streams() -> None:
    """A windowed (no-console) build has sys.stdout/stderr == None, which breaks any library
    that probes ``stream.isatty()`` (uvicorn's logger does). Point them at a safe sink."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is None:
            setattr(sys, name, open(os.devnull, "w"))  # noqa: SIM115


def _set_windows_app_id() -> None:
    """Give Windows a stable app identity so the taskbar groups us under our own name and icon."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Halcyon.CloseLoop")
    except Exception:
        pass


def run() -> int:
    import uvicorn

    from .api import create_app

    _ensure_std_streams()
    _set_windows_app_id()
    home = data_dir()
    db_path = str(home / "closeloop.db")
    _ensure_samples(home / "samples")
    port = int(os.environ.get("CLOSELOOP_PORT") or _free_port())

    app = create_app(db_path)
    # Open straight to the dashboard of the portfolio you last looked at (or your only one with data),
    # so reopening the app shows your report, not the portfolio grid. The frontend reads the same hash.
    try:
        start = app.state.store.pick_start_workspace()
    except Exception:
        start = None
    url = f"http://127.0.0.1:{port}/" + (f"#/w/{start}" if start else "")

    # log_config=None skips uvicorn's colourised log setup, which also probes isatty.
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    if not _wait_until_up(port):
        print("CloseLoop could not start its local server.", file=sys.stderr)
        return 1

    if os.environ.get("CLOSELOOP_NO_WINDOW"):
        print(f"{APP_NAME} is running at {url}")
        print(f"Your data and sample files are in: {home}")
        _idle(thread.is_alive)
        return 0

    def _open_in_browser() -> int:
        import webbrowser

        webbrowser.open(url)
        print(f"{APP_NAME} is running at {url} — close this window to stop.")
        print(f"Your data is in: {home}")
        _idle(thread.is_alive)
        return 0

    try:
        import webview  # type: ignore
    except ImportError:
        return _open_in_browser()

    try:
        webview.create_window(APP_NAME, url, width=WINDOW_W, height=WINDOW_H, min_size=(960, 640))
        webview.start()  # blocks until the window is closed
    except Exception as exc:  # no usable GUI backend at runtime — don't crash, fall back to a browser
        print(f"CloseLoop could not open a native window ({exc}); opening in your browser instead.",
              file=sys.stderr)
        return _open_in_browser()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
