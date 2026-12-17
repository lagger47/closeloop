"""HTTP API + static web app for CloseLoop AR."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, ar, builder
from .engine import period_label
from .ingest import IngestError
from .sample_data import COMPANY, generate_analyst_map, generate_ar
from .store import NotFound, Store

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
MAX_UPLOAD = 25 * 1024 * 1024
PARSE_CACHE_MAX = 8           # raw file frames kept in memory (least recently used dropped)
PREP_CACHE_MAX = 8            # prepared engine states (tidy frames + day-on-day diffs) per process
DAY_CACHE_MAX = 160           # per-day parsed frames + day-on-day diffs (≈ 2 workspaces' month+30d)
RESULT_CACHE_MAX = 200        # finished JSON responses (one per view a user has opened)
SCAN_INTERVAL = max(15, int(os.environ.get("CLOSELOOP_SCAN_SECS", "120")))   # auto-import poll period
SEEN_MAX = 500                # bound the per-workspace "already ingested" signature set


def _sig(obj) -> str:
    return hashlib.md5(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()  # noqa: S324


def downloads_dir() -> Path:
    """The user's Downloads folder, so the local app can save an export where people expect it.

    A packaged webview (and some locked-down corporate browsers) ignore ``<a download>`` links, so the
    server — which runs on the same machine — writes the file itself and tells the UI where it went.
    Falls back to the home folder, then the working directory, if Downloads can't be used.
    """
    env = os.environ.get("CLOSELOOP_DOWNLOADS")
    candidates = [Path(env)] if env else []
    candidates += [Path.home() / "Downloads", Path.home(), Path.cwd()]
    for d in candidates:
        try:
            d.mkdir(parents=True, exist_ok=True)
            if os.access(d, os.W_OK):
                return d
        except OSError:
            continue
    return Path.cwd()
DATE_RX = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
DATE_IN_NAME_RX = re.compile(r"(\d{4}-\d{2}-\d{2})")
FILTER_OPS = ("in", "not in", "==", "!=", ">", "<", ">=", "<=", "contains", "startswith")


class TableIn(BaseModel):
    title: str = "Table"
    subtitle: str = ""
    label: str | None = None
    columns: list[dict] = []
    rows: list[dict] = []


class SaveIn(BaseModel):
    filename: str
    data_b64: str
    folder: str | None = None


class ExportSettingsIn(BaseModel):
    mode: str = "ask"          # "ask": a Save-as dialog each time · "folder": always save into `folder`
    folder: str | None = None


SAVE_EXTS = {".csv", ".xlsx", ".html", ".pdf"}


def safe_filename(name: str) -> str:
    """Just a file name (no folders), with characters Windows refuses replaced."""
    base = re.split(r"[\\/]", str(name or ""))[-1]
    base = re.sub(r'[<>:"|?*\x00-\x1f]', "_", base).strip().strip(".") or "export"
    stem, dot, ext = base.rpartition(".")
    if not dot or f".{ext.lower()}" not in SAVE_EXTS:
        raise ValueError("Only .csv, .xlsx, .html and .pdf files can be saved.")
    return base[:150]


def writable_dir(folder: str) -> Path:
    d = Path(os.path.expandvars(os.path.expanduser(folder.strip().strip('"'))))
    if not d.is_dir():
        raise ValueError(f"The folder {d} doesn't exist.")
    if not os.access(d, os.W_OK):
        raise ValueError(f"You don't have permission to save in {d}. Pick another folder.")
    return d


def unique_path(folder: Path, filename: str) -> Path:
    target = folder / filename
    stem, ext = target.stem, target.suffix
    n = 1
    while target.exists():
        target = folder / f"{stem} ({n}){ext}"
        n += 1
    return target


class WorkspaceIn(BaseModel):
    name: str
    currency: str | None = None


class WorkspacePatch(BaseModel):
    name: str | None = None
    settings: dict | None = None


class MappingIn(BaseModel):
    mapping: dict


class AnalystRow(BaseModel):
    customer_no: str
    customer: str | None = None
    credit_analyst: str | None = None
    dispute_analyst: str | None = None
    email: str | None = None


class AnalystMapIn(BaseModel):
    rows: list[AnalystRow]


class AutoImportIn(BaseModel):
    enabled: bool | None = None
    path: str | None = None
    pattern: str | None = None


def create_app(db_path: str | None = None) -> FastAPI:
    db_path = db_path or os.environ.get("CLOSELOOP_DB", "closeloop.db")
    store = Store(db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # A daemon thread polls every workspace's watched path and ingests new files. It runs inside
        # the server process (the app is already open on the user's machine), touches only the paths
        # the user configured, and stops with the app. Disable with CLOSELOOP_NO_WATCHER=1.
        stop = threading.Event()
        app.state.watcher_stop = stop
        if not os.environ.get("CLOSELOOP_NO_WATCHER"):
            threading.Thread(target=_watch_loop, args=(stop,), daemon=True,
                             name="closeloop-autoimport").start()
        # Warm-up: build each portfolio's opening views in the background right after launch, so the
        # first screen the user opens is already computed instead of starting from cold.
        if not os.environ.get("CLOSELOOP_NO_WARMUP"):
            threading.Thread(target=_warmup, daemon=True, name="closeloop-warmup").start()
        yield
        stop.set()

    app = FastAPI(title="CloseLoop AR", version=__version__, lifespan=lifespan,
                  description="Daily global AR report in, management views out: AR by analyst, region, "
                              "plant, customer and more, with collections and deductions tracking.")
    app.state.store = store
    app.state.parse_cache = ar.LRUCache(PARSE_CACHE_MAX)
    app.state.prep_cache = {}
    app.state.day_cache = ar.LRUCache(DAY_CACHE_MAX)
    app.state.result_cache = {}
    app.state.prep_locks = {}
    _locks_guard = threading.Lock()

    def prep_lock(wid: str) -> threading.Lock:
        with _locks_guard:
            return app.state.prep_locks.setdefault(wid, threading.Lock())

    # Parsed copies of each stored day, kept next to the database so a relaunch skips re-reading the
    # CSV/Excel files (the slowest part of a cold start). Written and read only by this app.
    disk_cache = None if db_path == ":memory:" else Path(db_path).resolve().parent / (Path(db_path).name + ".cache")

    def _disk_name(wid: str, ds: dict) -> str:
        raw = f"{wid}|{ds['period']}|{ds['uploaded_at']}|{ds['filename']}|{pd.__version__}"
        return hashlib.sha1(raw.encode()).hexdigest() + ".pkl"  # noqa: S324

    def disk_get(wid: str, ds: dict):
        if disk_cache is None:
            return None
        f = disk_cache / _disk_name(wid, ds)
        if not f.is_file():
            return None
        try:
            return pd.read_pickle(f)  # noqa: S301 — our own cache file, written below
        except Exception:
            f.unlink(missing_ok=True)
            return None

    def disk_put(wid: str, ds: dict, value) -> None:
        if disk_cache is None:
            return
        try:
            disk_cache.mkdir(parents=True, exist_ok=True)
            tmp = disk_cache / (_disk_name(wid, ds) + ".tmp")
            pd.to_pickle(value, tmp)
            tmp.replace(disk_cache / _disk_name(wid, ds))
        except Exception:                       # a cache that can't be written is just a slower load
            logger.debug("disk cache write failed", exc_info=True)

    def disk_prune() -> None:
        """Drop cached copies of days that were replaced or deleted."""
        if disk_cache is None or not disk_cache.is_dir():
            return
        keep = {_disk_name(ws["id"], m) for ws in store.list_workspaces() for m in store.list_snapshot_meta(ws["id"])}
        for f in disk_cache.glob("*.pkl"):
            if f.name not in keep:
                f.unlink(missing_ok=True)

    def _warmup() -> None:
        try:
            disk_prune()
            for ws in store.list_workspaces():
                if ws.get("latest_period"):
                    try:
                        for dim in ("credit_analyst", "region", "bu"):   # what the Overview opens
                            build_cached(ws["id"], None, dim, None, None)
                        leaders(ws["id"], None)
                        portfolio()
                    except Exception:
                        logger.debug("warm-up skipped %s", ws["id"], exc_info=True)
        except Exception:
            logger.debug("warm-up failed", exc_info=True)

    # -------------------------------------------------------------- helpers
    def ws_or_404(wid: str) -> dict:
        try:
            return store.get_workspace(wid)
        except NotFound:
            raise HTTPException(404, "Workspace not found") from None

    def detect_as_of(info: dict, fname: str) -> str | None:
        a = str(info.get("as_of") or "")[:10]
        if DATE_RX.match(a):
            return a
        m = DATE_IN_NAME_RX.search(fname or "")
        if m and DATE_RX.match(m.group(1)):
            return m.group(1)
        return None

    def load_raw(wid: str, ds: dict):
        """One stored day's file as (frame, info), or None if it can't be read. Parsing a 6-7 MB ERP
        export is the dominant cost, so frames are kept in a small in-memory LRU and a pickle cache on
        disk, keyed by (workspace, day, upload time) so a re-upload of a day invalidates its entry."""
        cache = app.state.parse_cache
        key = (wid, ds["period"], ds["uploaded_at"])
        hit = cache.get(key)
        if hit is not None:
            return hit
        hit = disk_get(wid, ds)
        if hit is None:
            full = store.get_snapshot(wid, ds["period"])
            if full is None:
                return None
            try:
                df, info = builder.read_any(full["content"], ds["filename"], sheet=ds["info"].get("sheet"))
            except IngestError:
                return None
            if df.empty:
                return None
            hit = (df, info)
            disk_put(wid, ds, hit)
        cache[key] = hit
        return hit

    def snapshots(wid: str) -> tuple[list[tuple[str, object]], dict | None]:
        """Every stored day as (day, frame-or-loader). Only the latest readable day is read now; older
        days are zero-argument loaders the engine calls if a view needs them (this month and the last
        30 days), so months of history don't have to fit in memory."""
        metas = store.list_snapshot_meta(wid)           # metadata only — no file bytes per click
        latest = None
        while metas:
            latest = load_raw(wid, metas[-1])
            if latest is not None:
                break
            metas.pop()                                 # unreadable latest file: fall back a day
        if not metas:
            return [], None

        def loader(ds):
            def load():
                hit = load_raw(wid, ds)
                return hit[0] if hit is not None else pd.DataFrame()
            return load

        snaps: list[tuple[str, object]] = [(ds["period"], loader(ds)) for ds in metas[:-1]]
        snaps.append((metas[-1]["period"], latest[0]))
        return snaps, latest[1]

    _ROLE_KEYS = [r["key"] for r in ar.ROLES]

    def mapping_for(ws: dict, latest_df, info) -> dict:
        """The column mapping to apply to this file. A stored mapping is kept, but reconciled
        against the file's actual columns: any role whose stored column is no longer present
        (a new day's export with different headers) is re-detected, so daily ingestion keeps
        working without the user re-mapping. Rules, collectible set and overrides are preserved.

        Auto-detection (profile + suggest) is ~0.5s on a 6–8 MB file, so it is computed lazily —
        only when a stored column is actually missing. On the common daily path (headers unchanged)
        this returns the stored mapping untouched, keeping every click fast."""
        stored = ws.get("column_map")
        cols = {str(c) for c in latest_df.columns}
        _auto: dict = {}

        def auto() -> dict:
            if not _auto:
                _auto.update(ar.suggest_mapping(builder.profile(latest_df), info))
            return _auto

        if not stored:
            return auto()
        merged = dict(stored)
        for role in _ROLE_KEYS:
            col = merged.get(role)
            if col and str(col) not in cols:        # stored column missing in this file → re-detect
                if auto().get(role):
                    merged[role] = auto()[role]
                else:
                    merged.pop(role, None)
        if (not merged.get("amount") or str(merged.get("amount")) not in cols) and auto().get("amount"):
            merged["amount"] = auto()["amount"]     # never leave the book unvalued if we can help it
        return merged

    def prepared(wid: str, snaps, mapping: dict, amap: dict) -> tuple:
        # Parsing every snapshot into tidy frames + day-on-day diffs (ar._prepare) is the heavy
        # step and is identical across dimension / filter / day-step / analyst-drill calls. Cache it,
        # keyed by the days + their upload times + the mapping and analyst-map in force, so a new
        # upload or a mapping edit recomputes while ordinary clicks reuse it.
        sig = (tuple((p["period"], p["uploaded_at"]) for p in store.list_periods(wid)),
               _sig(mapping), _sig(amap))
        key = (wid, sig)
        cache = app.state.prep_cache
        hit = cache.get(key)
        if hit is not None:
            return hit
        with prep_lock(wid):                 # a click during warm-up waits for it, not a second build
            hit = cache.get(key)
            if hit is not None:
                return hit
            day_keys = {p["period"]: (wid, p["period"], p["uploaded_at"]) for p in store.list_snapshot_meta(wid)}
            dc = app.state.day_cache
            hit = ar._prepare(snaps, mapping, amap, day_cache=dc, day_keys=day_keys,
                              cache_tag=(_sig(mapping), _sig(amap)))
            cache[key] = hit
            if len(cache) > PREP_CACHE_MAX:
                for stale in list(cache)[: len(cache) - PREP_CACHE_MAX]:
                    cache.pop(stale, None)
        return hit

    def analyst_map(wid: str) -> dict:
        stored = store.get_analyst_map(wid)
        return stored.get("data", {}) if stored else {}

    def parse_filters(raw: str | None) -> list[dict] | None:
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise HTTPException(422, "filters must be valid JSON") from exc
        if not isinstance(data, list):
            raise HTTPException(422, "filters must be a JSON array")
        out = []
        for f in data:
            if isinstance(f, dict) and f.get("column"):
                op = str(f.get("op", "in"))
                if op not in FILTER_OPS:
                    raise HTTPException(422, f"unsupported filter op {op!r}")
                out.append({"column": str(f["column"]), "op": op, "value": f.get("value")})
        return out or None

    def state_sig(wid: str) -> str:
        """Changes whenever anything a report depends on changes: a day uploaded/replaced/deleted,
        the column mapping, the workspace settings (baseline, currency, …) or the analyst map."""
        ws = store.get_workspace(wid)
        am = store.get_analyst_map(wid) or {}
        return _sig([[(m["period"], m["uploaded_at"]) for m in store.list_snapshot_meta(wid)],
                     ws.get("column_map"), ws.get("settings"), ws.get("name"),
                     am.get("updated_at"), am.get("rows")])

    def day_key(wid: str, as_of: str | None) -> str | None:
        """'No date' means the latest day — the same view the UI then re-requests with that date
        spelled out — so both share one cache entry."""
        if as_of:
            return as_of
        meta = store.list_snapshot_meta(wid)
        return meta[-1]["period"] if meta else None

    def cached_json(name: str, wid: str, params, producer) -> Response:
        """Serve a finished view from memory when nothing it depends on has changed; otherwise build
        it, encode it once and keep the bytes. Opening a tab, day or dimension a second time is then
        instant instead of a full rebuild + JSON encode."""
        key = (name, wid, state_sig(wid), _sig(params))
        cache = app.state.result_cache
        body = cache.get(key)
        if body is None:
            body = json.dumps(jsonable_encoder(producer()), separators=(",", ":")).encode()
            cache[key] = body
            if len(cache) > RESULT_CACHE_MAX:
                for stale in list(cache)[: len(cache) - RESULT_CACHE_MAX]:
                    cache.pop(stale, None)
        return Response(content=body, media_type="application/json")

    def cached_obj(name: str, wid: str, params, producer):
        """Like cached_json but keeps the Python result (for exports and the portfolio cards)."""
        key = ("obj", name, wid, state_sig(wid), _sig(params))
        cache = app.state.result_cache
        if key not in cache:
            cache[key] = producer()
            if len(cache) > RESULT_CACHE_MAX:
                for stale in list(cache)[: len(cache) - RESULT_CACHE_MAX]:
                    cache.pop(stale, None)
        return cache[key]

    def build(wid: str, as_of: str | None, dimension: str | None, filters: list[dict] | None,
              top_n: int | None) -> dict:
        ws = ws_or_404(wid)
        snaps, info = snapshots(wid)
        if not snaps:
            # No usable snapshots. Distinguish "nothing uploaded yet" from "days are stored but their
            # saved files could not be re-read" — the latter would otherwise look like lost data (the
            # sidebar still counts the days) and must say what to do about it.
            if store.list_periods(wid):
                raise HTTPException(422, "The saved files for the uploaded days couldn't be read back "
                                         "with the current settings. Re-upload the latest day under "
                                         "Daily uploads, or check the amount/date columns in Columns & rules.")
            raise HTTPException(409, "Upload a daily global AR report to get started.")
        by_date = dict(snaps)
        periods = sorted(by_date)
        as_of = as_of or periods[-1]
        if as_of not in by_date:
            raise HTTPException(404, f"No snapshot for {as_of}.")
        mapping = mapping_for(ws, by_date[periods[-1]], info)
        amap = analyst_map(wid)
        if not mapping.get("amount"):
            raise HTTPException(422, "Map the column that holds each open item's amount so the app "
                                     "can value the book.")
        try:
            prep = prepared(wid, snaps, mapping, amap)
            res = ar.run(snaps, mapping, amap, as_of=as_of,
                         dimension=dimension or "credit_analyst", filters=filters, top_n=top_n,
                         baseline=ws["settings"].get("baseline"), prepared=prep,
                         currency=ws["settings"].get("currency", "USD"))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:  # a stale mapping or odd export must never 500 the dashboard
            logger.exception("report build failed for %s", wid)
            raise HTTPException(422, "Couldn't read this report with the current column mapping "
                                     f"({type(exc).__name__}). Open Columns & rules to check the "
                                     "amount and date columns.") from exc
        cur = ws["settings"].get("currency", "USD")
        co = ws["settings"].get("company_name") or ws["name"]
        src = store.get_snapshot(wid, as_of)
        i = periods.index(as_of)
        prior = periods[i - 1] if i > 0 else None
        res.update({
            "period": as_of, "period_label": period_label(as_of),
            "period_labels": {p: period_label(p) for p in periods},
            "workspace": {"id": wid, "name": ws["name"], "company_name": co, "currency": cur},
            "comparatives": {"prior": prior, "prior_label": period_label(prior) if prior else None},
            "source": {"filename": src["filename"] if src else None,
                       "uploaded_at": src["uploaded_at"] if src else None},
            "roles": ar.ROLES, "mapping": mapping,
            "analyst_map_rows": (store.get_analyst_map(wid) or {}).get("rows", 0),
        })
        return res

    def preview_mapping(wid: str, mapping: dict) -> dict:
        snaps, _ = snapshots(wid)
        if not snaps:
            return {"types": [], "collectible": None, "total_rows": 0}
        latest_date = sorted(dict(snaps))[-1]
        latest = dict(snaps)[latest_date]
        try:
            frame, _ = ar.parse_snapshot(latest, mapping, analyst_map(wid), latest_date)
            return ar.preview(frame, mapping)
        except ValueError as exc:  # e.g. amount column not mapped — surface it, don't 500
            return {"types": [], "collectible": None, "total_rows": 0, "error": str(exc)}
        except Exception as exc:  # any parsing edge case must not take the mapping page down
            logger.exception("preview_mapping failed for %s", wid)
            return {"types": [], "collectible": None, "total_rows": 0,
                    "error": f"Could not classify rows with this mapping ({type(exc).__name__}). "
                             "Check the column mapping below."}

    # -------------------------------------------------------------- meta
    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/meta")
    def meta():
        return {"version": __version__, "company": COMPANY, "roles": ar.ROLES,
                "dimensions": ar.DIMENSIONS, "types": ar.TYPES, "ops": ar.OPS,
                "analyst_columns": ar.ANALYST_MAP_COLUMNS, "default_baseline": ar.DEFAULT_BASELINE,
                "baseline_bases": [{"key": "open", "label": "Total AR"}, {"key": "past_due", "label": "Past due"}]}

    @app.get("/api/start")
    def start():
        """Which portfolio the app should open on at launch (the last one viewed, or the only one
        with data). The desktop launcher and the web boot path both use this so a reopen lands on
        the dashboard rather than the portfolio grid."""
        return {"workspace": store.pick_start_workspace()}

    # -------------------------------------------------------------- workspaces
    @app.get("/api/workspaces")
    def list_ws():
        return store.list_workspaces()

    @app.post("/api/workspaces", status_code=201)
    def create_ws(body: WorkspaceIn):
        try:
            settings = {"currency": body.currency} if body.currency else None
            return store.create_workspace(body.name, settings=settings, kind="ar")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/workspaces/{wid}")
    def get_ws(wid: str):
        return ws_or_404(wid)

    @app.post("/api/workspaces/{wid}/opened", status_code=204)
    def mark_opened(wid: str):
        """Record that the user is looking at this portfolio, so the next launch reopens it."""
        ws_or_404(wid)
        store.set_meta("last_workspace", wid)
        return Response(status_code=204)

    @app.patch("/api/workspaces/{wid}")
    def patch_ws(wid: str, body: WorkspacePatch):
        ws_or_404(wid)
        try:
            return store.update_workspace(wid, name=body.name, settings=body.settings)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/api/workspaces/{wid}", status_code=204)
    def delete_ws(wid: str):
        ws_or_404(wid)
        store.delete_workspace(wid)
        return Response(status_code=204)

    @app.post("/api/demo", status_code=201)
    def demo():
        ws = store.create_workspace(COMPANY, kind="ar")
        wid = ws["id"]
        snaps = generate_ar()
        for day, df in snaps:
            content = df.to_csv(index=False).encode()
            store.save_snapshot(wid, day, f"Global_AR_Report_{day}.csv", content,
                                {"as_of": day}, int(len(df)), [])
        mapping = ar.suggest_mapping(builder.profile(snaps[0][1]))
        store.set_column_map(wid, mapping)
        amap = ar.parse_analyst_map(generate_analyst_map())
        store.save_analyst_map(wid, amap, "Analyst_Mapping.csv")
        return store.get_workspace(wid)

    @app.get("/api/portfolio")
    def portfolio():
        out = []
        for ws in store.list_workspaces():
            card = {"workspace": ws, "as_of": ws["latest_period"], "open": None, "past_due": None,
                    "pastdue_pct": None, "collected": None, "currency": ws["settings"].get("currency", "USD")}
            if ws["latest_period"]:
                try:
                    def card_numbers(wid=ws["id"]):
                        r = build(wid, None, "credit_analyst", None, None)
                        t = r["team"]
                        return {"as_of": r["as_of"], "open": t["open"], "past_due": t["past_due"],
                                "pastdue_pct": t["pastdue_pct"], "collected": t["collected"],
                                "currency": r["workspace"]["currency"]}
                    card.update(cached_obj("card", ws["id"], [], card_numbers))
                except HTTPException:
                    pass
            out.append(card)
        return {"company": COMPANY, "workspaces": out}

    # -------------------------------------------------------------- upload / ingest
    def ingest_bytes(wid: str, content: bytes, fname: str, period: str | None = None) -> dict:
        """Parse one daily global-AR-report file and file it under its snapshot date. Shared by the
        manual upload endpoint and the auto-import watcher so both behave identically. Raises
        IngestError / ValueError on bad input."""
        if len(content) > MAX_UPLOAD:
            raise ValueError("File is larger than 25 MB.")
        df, info = builder.read_any(content, fname)          # may raise IngestError
        if df.empty:
            raise ValueError("No data rows found in the file.")
        if period and not DATE_RX.match(period):
            raise ValueError("period must look like YYYY-MM-DD")
        as_of = period or detect_as_of(info, fname)
        warnings = [] if as_of else ["No snapshot date found in the file or filename; filed under today."]
        as_of = as_of or date.today().isoformat()
        store.save_snapshot(wid, as_of, fname, content, info, int(len(df)), warnings)
        if not store.get_workspace(wid).get("column_map"):
            store.set_column_map(wid, ar.suggest_mapping(builder.profile(df), info))
        return {"period": as_of, "rows": int(len(df)), "warnings": warnings}

    @app.post("/api/workspaces/{wid}/upload")
    async def upload(wid: str, file: UploadFile = File(...), period: str | None = Form(None)):
        ws_or_404(wid)
        content = await file.read()
        try:
            res = ingest_bytes(wid, content, file.filename or "upload.csv", period)
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(413 if "25 MB" in str(exc) else 422, str(exc)) from exc
        ws = store.get_workspace(wid)
        return {"period": res["period"], "rows": res["rows"], "warnings": res["warnings"],
                "mapping": ws["column_map"], "roles": ar.ROLES, "workspace": ws,
                "preview": preview_mapping(wid, ws["column_map"])}

    @app.get("/api/workspaces/{wid}/periods")
    def periods(wid: str):
        ws_or_404(wid)
        return [{**p, "label": period_label(p["period"])} for p in store.list_periods(wid)]

    @app.delete("/api/workspaces/{wid}/periods/{period}", status_code=204)
    def delete_period(wid: str, period: str):
        ws_or_404(wid)
        try:
            store.delete_period(wid, period)
        except NotFound:
            raise HTTPException(404, "Snapshot not found") from None
        return Response(status_code=204)

    # -------------------------------------------------------------- auto-import (folder watch)
    def public_ai(ai: dict) -> dict:
        """The auto-import config as the UI sees it — the `seen` signature set replaced by a count."""
        return {"enabled": bool(ai.get("enabled")), "path": ai.get("path") or "",
                "pattern": ai.get("pattern") or "", "ingested": len(ai.get("seen") or {}),
                "last_scan": ai.get("last_scan"), "last_result": ai.get("last_result"),
                "interval_secs": SCAN_INTERVAL}

    def scan_workspace(wid: str) -> dict:
        """Look at the watched path and ingest any file not seen before. Read-only on disk;
        dedups by (name, mtime, size); each file replaces its own snapshot date, so re-running is
        safe. Never raises — a bad file or path is reported in the result, not thrown."""
        ai = store.get_auto_import(wid)
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if not ai.get("enabled") or not (ai.get("path") or "").strip():
            return {"ok": False, "error": "Auto-import is off or no path is set.", "scanned": 0,
                    "imported": [], "errors": [], "at": at}
        base = Path(ai["path"].strip()).expanduser()
        pats = [p.strip() for p in (ai.get("pattern") or "*.csv").split(";") if p.strip()] or ["*.csv"]
        files: list[Path] = []
        if base.is_dir():
            for pat in pats:
                files += [f for f in base.glob(pat) if f.is_file()]
        elif base.is_file():
            files = [base]
        else:
            res = {"ok": False, "error": f"Path not found: {base}", "scanned": 0,
                   "imported": [], "errors": [], "at": at}
            store.update_auto_import(wid, {"last_scan": at, "last_result": res})
            return res
        seen = dict(ai.get("seen") or {})
        imported: list[dict] = []
        errors: list[dict] = []
        for f in sorted(set(files)):
            try:
                st = f.stat()
                sig = f"{f.name}:{int(st.st_mtime)}:{st.st_size}"
                if sig in seen:
                    continue
                out = ingest_bytes(wid, f.read_bytes(), f.name)
                seen[sig] = out["period"]
                imported.append({"file": f.name, "period": out["period"], "rows": out["rows"]})
            except (IngestError, ValueError, OSError) as exc:
                errors.append({"file": f.name, "error": str(exc)})
            except Exception as exc:  # never let one odd file kill the watcher
                logger.exception("auto-import failed on %s", f)
                errors.append({"file": f.name, "error": f"{type(exc).__name__}: {exc}"})
        if len(seen) > SEEN_MAX:                      # keep the newest signatures only
            for old in list(seen)[: len(seen) - SEEN_MAX]:
                seen.pop(old, None)
        res = {"ok": True, "scanned": len(set(files)), "imported": imported, "errors": errors, "at": at}
        store.update_auto_import(wid, {"seen": seen, "last_scan": at, "last_result": res})
        return res

    @app.get("/api/workspaces/{wid}/auto-import")
    def get_auto_import(wid: str):
        ws_or_404(wid)
        return public_ai(store.get_auto_import(wid))

    @app.put("/api/workspaces/{wid}/auto-import")
    def put_auto_import(wid: str, body: AutoImportIn):
        ws_or_404(wid)
        changes = {k: v for k, v in body.model_dump().items() if v is not None}
        if "path" in changes:
            changes["path"] = changes["path"].strip()
            if changes["path"] != (store.get_auto_import(wid).get("path") or ""):
                changes["seen"] = {}                  # a new path gets a clean, full scan
        ai = store.update_auto_import(wid, changes)
        return public_ai(ai)

    @app.post("/api/workspaces/{wid}/auto-import/scan")
    def scan_now(wid: str):
        ws_or_404(wid)
        result = scan_workspace(wid)
        return {"result": result, "config": public_ai(store.get_auto_import(wid))}

    # -------------------------------------------------------------- column mapping + rules
    @app.get("/api/workspaces/{wid}/mapping")
    def get_mapping(wid: str):
        ws = ws_or_404(wid)
        snaps, info = snapshots(wid)
        if not snaps:
            raise HTTPException(409, "Upload a daily global AR report first.")
        latest = dict(snaps)[sorted(dict(snaps))[-1]]
        mapping = mapping_for(ws, latest, info)
        prof = builder.profile(latest)
        return {"mapping": mapping, "roles": ar.ROLES, "ops": ar.OPS, "types": ar.TYPES,
                "columns": [p["name"] for p in prof], "profile": prof,
                "preview": preview_mapping(wid, mapping)}

    @app.put("/api/workspaces/{wid}/mapping")
    def put_mapping(wid: str, body: MappingIn):
        ws_or_404(wid)
        mapping = body.mapping or {}
        if not mapping.get("amount"):
            raise HTTPException(422, "Map the open-amount column so the app can value the book.")
        store.set_column_map(wid, mapping)
        return {"ok": True, "mapping": mapping, "preview": preview_mapping(wid, mapping)}

    # -------------------------------------------------------------- analyst mapping
    @app.get("/api/workspaces/{wid}/analysts")
    def get_analysts(wid: str):
        ws_or_404(wid)
        stored = store.get_analyst_map(wid)
        data = stored.get("data", {}) if stored else {}
        rows = sorted(data.values(), key=lambda r: str(r.get("customer_no")))
        return {"rows": rows, "count": len(rows), "columns": ar.ANALYST_MAP_COLUMNS,
                "filename": stored.get("filename") if stored else None,
                "updated_at": stored.get("updated_at") if stored else None}

    @app.put("/api/workspaces/{wid}/analysts")
    def put_analysts(wid: str, body: AnalystMapIn):
        ws_or_404(wid)
        data = {}
        for r in body.rows:
            key = (r.customer_no or "").strip()
            if not key:
                continue
            data[key] = {"customer_no": key, "customer": r.customer, "credit_analyst": r.credit_analyst,
                         "dispute_analyst": r.dispute_analyst or r.credit_analyst, "email": r.email}
        store.save_analyst_map(wid, data, "edited in app")
        return {"ok": True, "count": len(data)}

    @app.post("/api/workspaces/{wid}/analysts/upload")
    async def upload_analysts(wid: str, file: UploadFile = File(...)):
        ws_or_404(wid)
        content = await file.read()
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "File is larger than 25 MB.")
        try:
            df, _ = builder.read_any(content, file.filename or "analysts.csv")
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        data = ar.parse_analyst_map(df)
        if not data:
            raise HTTPException(422, "Could not find a customer column in the mapping file.")
        store.save_analyst_map(wid, data, file.filename)
        return {"ok": True, "count": len(data), "filename": file.filename}

    # -------------------------------------------------------------- report + export
    @app.get("/api/workspaces/{wid}/report")
    def report(wid: str, as_of: str | None = None, dimension: str | None = None,
               filters: str | None = None, top_n: int | None = None):
        ws_or_404(wid)
        return build_cached(wid, as_of, dimension, parse_filters(filters), top_n)

    def build_cached(wid: str, as_of: str | None, dimension: str | None, flt, top_n) -> Response:
        return cached_json("report", wid, [day_key(wid, as_of), dimension or "credit_analyst", flt, top_n],
                           lambda: build(wid, as_of, dimension, flt, top_n))

    @app.get("/api/workspaces/{wid}/analyst")
    def analyst_detail(wid: str, name: str, dimension: str = "credit_analyst", as_of: str | None = None):
        ws_or_404(wid)
        return cached_json("analyst", wid, [name, dimension, day_key(wid, as_of)],
                           lambda: _analyst_detail(wid, name, dimension, as_of))

    def _analyst_detail(wid: str, name: str, dimension: str, as_of: str | None):
        ws = ws_or_404(wid)
        snaps, info = snapshots(wid)
        if not snaps:
            raise HTTPException(409, "Upload a daily global AR report first.")
        mapping = mapping_for(ws, dict(snaps)[sorted(dict(snaps))[-1]], info)
        amap = analyst_map(wid)
        try:
            prep = prepared(wid, snaps, mapping, amap)
            res = ar.analyst_report(snaps, mapping, amap, dimension, name, as_of=as_of,
                                    baseline=ws["settings"].get("baseline"), prepared=prep)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        res["currency"] = ws["settings"].get("currency", "USD")
        res["period_labels"] = {p: period_label(p) for p in res["periods"]}
        return res

    @app.get("/api/workspaces/{wid}/explore")
    def explore(wid: str, as_of: str | None = None, compare: str | None = None,
                filters: str | None = None, top: int = 10):
        ws = ws_or_404(wid)
        snaps, info = snapshots(wid)
        if not snaps:
            raise HTTPException(409, "Upload a daily global AR report first.")
        periods = sorted(dict(snaps))
        mapping = mapping_for(ws, dict(snaps)[periods[-1]], info)
        amap = analyst_map(wid)
        try:
            prep = prepared(wid, snaps, mapping, amap)
            res = ar.explore(snaps, mapping, amap, as_of=as_of, compare=compare,
                             filters=parse_filters(filters), top=max(3, min(int(top), 25)),
                             baseline=ws["settings"].get("baseline"), prepared=prep)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        res["currency"] = ws["settings"].get("currency", "USD")
        res["period_labels"] = {p: period_label(p) for p in res["periods"]}
        return res

    def leadership(wid: str, as_of: str | None) -> tuple[dict, dict]:
        """Build the leadership pack (overall + analyst + customer-group, with trend) for export."""
        ws_or_404(wid)
        return cached_obj("leadership", wid, [day_key(wid, as_of)], lambda: _leadership(wid, as_of))

    def _leadership(wid: str, as_of: str | None) -> tuple[dict, dict]:
        ws = ws_or_404(wid)
        snaps, info = snapshots(wid)
        if not snaps:
            raise HTTPException(409, "Upload a daily global AR report to get started.")
        mapping = mapping_for(ws, dict(snaps)[sorted(dict(snaps))[-1]], info)
        if not mapping.get("amount"):
            raise HTTPException(422, "Map the open-amount column before exporting.")
        amap = analyst_map(wid)
        try:
            prep = prepared(wid, snaps, mapping, amap)
            rep = ar.leadership(snaps, mapping, amap, as_of=as_of,
                                baseline=ws["settings"].get("baseline"), prepared=prep,
                                currency=ws["settings"].get("currency", "USD"))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            logger.exception("leadership export failed for %s", wid)
            raise HTTPException(422, f"Couldn't build the report ({type(exc).__name__}: {exc}). "
                                     "Check the column mapping under Columns & rules.") from exc
        return ws, rep

    @app.get("/api/workspaces/{wid}/breakdown")
    def breakdown(wid: str, dimension: str = "credit_analyst", as_of: str | None = None,
                  compare: str | None = None, filters: str | None = None):
        """Any dimension with each figure's change vs the last day, the month start and a chosen day."""
        ws_or_404(wid)
        flt = parse_filters(filters)

        def produce():
            ws = ws_or_404(wid)
            snaps, info = snapshots(wid)
            if not snaps:
                raise HTTPException(409, "Upload a daily global AR report first.")
            mapping = mapping_for(ws, dict(snaps)[sorted(dict(snaps))[-1]], info)
            amap = analyst_map(wid)
            try:
                prep = prepared(wid, snaps, mapping, amap)
                res = ar.breakdown(snaps, mapping, amap, dimension=dimension, as_of=as_of, compare=compare,
                                   filters=flt, baseline=ws["settings"].get("baseline"), prepared=prep)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except Exception as exc:
                logger.exception("breakdown failed for %s", wid)
                raise HTTPException(422, f"Couldn't build the breakdown ({type(exc).__name__}: {exc}).") from exc
            res["currency"] = ws["settings"].get("currency", "USD")
            res["period_labels"] = {p: period_label(p) for p in res["periods"]}
            return res
        return cached_json("breakdown", wid, [dimension, day_key(wid, as_of), compare, flt], produce)

    @app.get("/api/workspaces/{wid}/cfo")
    def cfo(wid: str, group: str = "plant", as_of: str | None = None, filters: str | None = None):
        """The Summary tab: a business dimension (plant by default) broken down customer by customer for
        AR, past due, disputes and promises to pay, plus customer trends, movers and promises kept."""
        ws_or_404(wid)
        flt = parse_filters(filters)

        def produce():
            ws = ws_or_404(wid)
            snaps, info = snapshots(wid)
            if not snaps:
                raise HTTPException(409, "Upload a daily global AR report first.")
            mapping = mapping_for(ws, dict(snaps)[sorted(dict(snaps))[-1]], info)
            amap = analyst_map(wid)
            try:
                prep = prepared(wid, snaps, mapping, amap)
                res = ar.cfo(snaps, mapping, amap, as_of=as_of, group=group, filters=flt, prepared=prep)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except Exception as exc:
                logger.exception("cfo view failed for %s", wid)
                raise HTTPException(422, f"Couldn't build the summary ({type(exc).__name__}: {exc}).") from exc
            res["currency"] = ws["settings"].get("currency", "USD")
            return res
        return cached_json("cfo", wid, [group, day_key(wid, as_of), flt], produce)

    @app.get("/api/workspaces/{wid}/leaders")
    def leaders(wid: str, as_of: str | None = None):
        """The leader view (month trend, region/country/analyst/plant tables, top customers) as JSON —
        the same pack the exports carry, so the page and the downloads always agree."""
        ws_or_404(wid)

        def produce():
            ws, rep = leadership(wid, as_of)
            return {**rep, "currency": ws["settings"].get("currency", "USD"),
                    "period_labels": {p: period_label(p) for p in rep["periods"]},
                    "workspace_name": ws.get("name")}
        return cached_json("leaders", wid, [day_key(wid, as_of)], produce)

    # ------------------------------------------------------------ exports: any table, saved anywhere
    def export_dir() -> Path:
        """Where exports go when the user isn't asked each time: their chosen folder, else Downloads."""
        folder = store.get_meta("export_folder")
        if folder:
            try:
                return writable_dir(folder)
            except ValueError:
                pass
        return downloads_dir()

    def json_only(request: Request) -> None:
        # a JSON body forces a CORS preflight, so no other website can make this local app write files
        if not request.headers.get("content-type", "").lower().startswith("application/json"):
            raise HTTPException(415, "Send JSON.")

    @app.get("/api/export-settings")
    def get_export_settings():
        return {"mode": store.get_meta("export_mode") or "ask", "folder": store.get_meta("export_folder") or "",
                "default_folder": str(downloads_dir())}

    @app.put("/api/export-settings")
    def put_export_settings(body: ExportSettingsIn, request: Request):
        json_only(request)
        if body.mode not in ("ask", "folder"):
            raise HTTPException(422, "mode must be 'ask' or 'folder'")
        folder = ""
        if body.folder and body.folder.strip():
            try:
                folder = str(writable_dir(body.folder))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if body.mode == "folder" and not folder:
            folder = str(downloads_dir())
        store.set_meta("export_mode", body.mode)
        store.set_meta("export_folder", folder)
        return get_export_settings()

    @app.post("/api/table.xlsx")
    def table_xlsx(body: TableIn, request: Request):
        """The table on screen (as sorted and filtered) as a formatted Excel workbook."""
        json_only(request)
        if len(body.rows) > 500_000:
            raise HTTPException(413, "That table is too large to export.")
        data = ar.table_to_excel(body.title, body.columns, body.rows, body.label, body.subtitle)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.post("/api/files/save")
    def save_file(body: SaveIn, request: Request):
        """Write an export into a folder on this computer: the one given, else the chosen export folder,
        else Downloads. Used when the window can't show a Save-as dialog."""
        json_only(request)
        try:
            name = safe_filename(body.filename)
            folder = writable_dir(body.folder) if body.folder else export_dir()
            data = base64.b64decode(body.data_b64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(422, str(exc)) from exc
        if len(data) > 200 * 1024 * 1024:
            raise HTTPException(413, "That file is too large.")
        target = unique_path(folder, name)
        try:
            target.write_bytes(data)
        except OSError as exc:
            raise HTTPException(500, f"Couldn't save to {folder} ({exc.strerror or exc}). "
                                     "Pick another folder under Export › Where to save.") from exc
        store.set_meta("last_export_dir", str(target.parent))
        return {"saved": True, "path": str(target), "folder": str(target.parent), "filename": target.name}

    def excel_report(wid: str, as_of: str | None) -> tuple[dict, dict, bytes]:
        """The Excel report: the leadership pack plus the top-N sheets (customers by past due, plants'
        disputes by reason)."""
        ws, rep = leadership(wid, as_of)

        def summary():
            snaps, info = snapshots(wid)
            mapping = mapping_for(ws, dict(snaps)[sorted(dict(snaps))[-1]], info)
            amap = analyst_map(wid)
            return ar.cfo(snaps, mapping, amap, as_of=rep["as_of"], group="plant",
                          prepared=prepared(wid, snaps, mapping, amap), all_customers=True)
        try:
            sx = cached_obj("summary_xl", wid, [day_key(wid, as_of)], summary)
        except Exception:  # never lose the whole export over the extra sheets
            logger.exception("summary sheets failed for %s", wid)
            sx = None
        company = ws["settings"].get("company_name") or ws["name"]
        data = ar.to_excel({**rep, "summary_xl": sx} if sx else rep, company, ws["settings"].get("currency", "USD"))
        return ws, rep, data

    @app.get("/api/workspaces/{wid}/export.xlsx")
    def export_xlsx(wid: str, as_of: str | None = None, dimension: str | None = None, filters: str | None = None):
        ws, rep, data = excel_report(wid, as_of)
        name = re.sub(r"[^A-Za-z0-9]+", "_", ws["name"]).strip("_") or "ar"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}_AR_leadership_{rep["as_of"]}.xlsx"'})

    @app.post("/api/workspaces/{wid}/save.xlsx")
    def save_xlsx(wid: str, as_of: str | None = None):
        """Write the Excel report to the user's Downloads folder and return the path.

        This is how the desktop window (and any browser that blocks attachment downloads) gets the
        file: the local server saves it directly, and the UI shows exactly where it landed."""
        ws, rep, data = excel_report(wid, as_of)
        name = re.sub(r"[^A-Za-z0-9]+", "_", ws["name"]).strip("_") or "ar"
        filename = f'{name}_AR_leadership_{rep["as_of"]}.xlsx'
        target = unique_path(export_dir(), filename)
        try:
            target.write_bytes(data)
        except OSError as exc:
            raise HTTPException(500, f"Couldn't save the Excel file ({exc.strerror or exc}). "
                                     "Check that the Downloads folder is writable.") from exc
        store.set_meta("last_export_dir", str(target.parent))
        return {"saved": True, "path": str(target), "folder": str(target.parent), "filename": filename}

    @app.get("/api/workspaces/{wid}/export.html", response_class=HTMLResponse)
    def export_html(wid: str, as_of: str | None = None, dimension: str | None = None, filters: str | None = None):
        ws, rep = leadership(wid, as_of)
        company = ws["settings"].get("company_name") or ws["name"]
        return HTMLResponse(ar.to_html(rep, company, ws["settings"].get("currency", "USD")))

    @app.get("/api/workspaces/{wid}/audit")
    def audit(wid: str):
        ws_or_404(wid)
        return store.audit_log(wid)

    # -------------------------------------------------------------- web
    UI_DIR = WEB_DIR / "ui"           # the React app (built from frontend/, shipped prebuilt)

    @app.get("/", include_in_schema=False)
    def index():
        # The React app when it is built into the package; the classic page otherwise.
        if (UI_DIR / "index.html").is_file():
            return FileResponse(UI_DIR / "index.html", headers={"Cache-Control": "no-cache"})
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/classic", include_in_schema=False)
    def classic():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    if UI_DIR.is_dir():
        app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    # The poll loop used by the lifespan handler above (defined here so it closes over `store`
    # and `scan_workspace`; it is only ever called once the app has started).
    def _watch_loop(stop: threading.Event) -> None:
        while not stop.wait(SCAN_INTERVAL):
            try:
                for ws in store.list_workspaces():
                    ai = store.get_auto_import(ws["id"])
                    if ai.get("enabled") and (ai.get("path") or "").strip():
                        scan_workspace(ws["id"])
            except Exception:
                logger.exception("auto-import watcher cycle failed")

    return app
