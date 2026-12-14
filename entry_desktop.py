"""PyInstaller entry point: launch the CloseLoop desktop app. See packaging/closeloop.spec."""

from closeloop.desktop import run

if __name__ == "__main__":
    raise SystemExit(run())
