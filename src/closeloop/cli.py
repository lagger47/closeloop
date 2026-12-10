"""Command line: run the web app, or produce a pack headlessly (great for automation).

    closeloop serve --port 8000
    closeloop demo --out ./samples
    closeloop report history.csv TB_2026-11.xlsx --xlsx pack.xlsx --html pack.html
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from .engine import build_report
from .export import to_excel, to_html
from .ingest import IngestError, ingest_path
from .sample_data import (
    generate_bank_sample,
    write_aging_samples,
    write_register_sample,
    write_samples,
    write_team_report_sample,
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="closeloop", description="Month-end close on autopilot.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Run the web app")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--db", default="closeloop.db")

    d = sub.add_parser("demo", help="Write demo input files")
    d.add_argument("--out", default="samples")

    r = sub.add_parser("report", help="Build a report from one or more ledger files")
    r.add_argument("files", nargs="+")
    r.add_argument("--period", help="Report period YYYY-MM (default: latest)")
    r.add_argument("--company", default="My Company")
    r.add_argument("--currency", default="USD")
    r.add_argument("--materiality", type=float, help="Absolute materiality threshold")
    r.add_argument("--xlsx", help="Write Excel pack to this path")
    r.add_argument("--html", help="Write HTML report to this path")

    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(args.db), host=args.host, port=args.port)
        return 0

    if args.cmd == "demo":
        paths = [*write_samples(args.out), write_register_sample(args.out, "ar"), write_register_sample(args.out, "ap"),
                 write_team_report_sample(args.out), *write_aging_samples(args.out)]
        bank, gl = generate_bank_sample()
        out = Path(args.out)
        (out / "Bank_Statement_Nov-26.csv").write_bytes(bank)
        (out / "GL_Cash_Nov-26.csv").write_bytes(gl)
        paths += [out / "Bank_Statement_Nov-26.csv", out / "GL_Cash_Nov-26.csv"]
        print("\n".join(f"Wrote {p}" for p in paths))
        return 0

    frames, warnings = [], []
    try:
        for f in args.files:
            res = ingest_path(f)
            frames.append(res.lines)
            warnings += [f"{Path(f).name}: {w}" for w in res.warnings]
    except (IngestError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    # later files win for the same period (a re-run month replaces the old one)
    last_src = {}
    for i, fr in enumerate(frames):
        for p in fr["period"].unique():
            last_src[p] = i
    lines = pd.concat([fr[fr["period"].map(lambda p, i=i: last_src[p] == i)] for i, fr in enumerate(frames)],
                      ignore_index=True)
    settings = {"company_name": args.company, "currency": args.currency}
    if args.materiality:
        settings["materiality_abs"] = args.materiality
    try:
        rep = build_report(lines, args.period, settings=settings, ingest_warnings=warnings, workspace_name=args.company)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(rep["narrative"]["markdown"])
    print(f"\nClose confidence: {rep['score']['value']}/100 ({rep['score']['grade']})")
    if args.xlsx:
        Path(args.xlsx).write_bytes(to_excel(rep))
        print(f"Excel pack -> {args.xlsx}")
    if args.html:
        Path(args.html).write_text(to_html(rep), encoding="utf-8")
        print(f"HTML report -> {args.html}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
