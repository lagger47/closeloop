"""Command line: run the web app, open the desktop window, or write demo files.

    closeloop serve --port 8000
    closeloop desktop
    closeloop demo --out ./samples
"""

from __future__ import annotations

import argparse

from .sample_data import write_all_samples


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="closeloop", description="CloseLoop AR — management views from the daily AR report.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Run the web app")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--db", default="closeloop.db")

    sub.add_parser("desktop", help="Run CloseLoop in its own window (no browser)")

    d = sub.add_parser("demo", help="Write demo global-AR-report and analyst-mapping files")
    d.add_argument("--out", default="samples")

    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(args.db), host=args.host, port=args.port)
        return 0

    if args.cmd == "desktop":
        from .desktop import run as run_desktop

        return run_desktop()

    if args.cmd == "demo":
        paths = write_all_samples(args.out)
        print("\n".join(f"Wrote {p}" for p in paths))
        return 0

    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
