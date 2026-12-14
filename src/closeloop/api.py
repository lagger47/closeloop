"""HTTP API + static web app."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, assistant, builder, contest, recon
from . import template as tpl
from .engine import DEFAULT_CHECKLIST, build_report, period_label
from .export import markdown_html, rec_excel, to_excel, to_html
from .formulas import FormulaError, parse
from .group import build_group
from .ingest import IngestError, ingest_bytes, parse_period
from .llm import get_provider
from .mapping import CATEGORIES, OPEX_SUBCATEGORIES, validate_category
from .sample_data import COMPANY, generate, register_snapshots
from .store import NotFound, Store
from .subledger import CHECKLISTS, build_subledger_report, detect_kind, ingest_docs, peek_headers

WEB_DIR = Path(__file__).parent / "web"
MAX_UPLOAD = 25 * 1024 * 1024
DEMO_BRIEF = ("This is our customer aging summary. Group by Customer and Sales Rep, compare with last month, "
              "flag anything over 90 days and customers over their credit limit. Show the top 15.")
REC_CHECKLIST = [("adjustments_posted", "Bank fees and interest booked in the GL"),
                 ("prepared", "Reconciliation prepared and attached to the close"),
                 ("approved", "Reviewed and approved by the controller")]
PERIOD_RX = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DATE_RX = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
DATE_IN_NAME_RX = re.compile(r"(\d{4}-\d{2}-\d{2})")


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str | None = Field(default=None, pattern="^(ledger|ar|ap|custom|bank_rec|collections)$")


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    settings: dict | None = None
    kind: str | None = Field(default=None, pattern="^(ledger|ar|ap|custom|bank_rec|collections)$")


class MappingIn(BaseModel):
    category: str | None
    subcategory: str | None = None


class KpiIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    formula: str = Field(min_length=1, max_length=500)
    format: str = Field(default="number", pattern="^(number|money|pct|ratio)$")
    polarity: int = Field(default=1, ge=-1, le=1)


class NoteIn(BaseModel):
    text: str = Field(default="", max_length=4000)
    author: str | None = Field(default=None, max_length=80)


class BindingIn(BaseModel):
    type: str = Field(pattern="^(metric|account|formula|none)$")
    key: str | None = Field(default=None, max_length=500)
    pct: bool = False


class AskIn(BaseModel):
    question: str = Field(min_length=0, max_length=1000)
    period: str | None = None


class RecipeIn(BaseModel):
    recipe: dict | None = None
    brief: str | None = Field(default=None, max_length=4000)
    reset: bool = False


class ChecklistIn(BaseModel):
    done: bool


class CollMappingIn(BaseModel):
    mapping: dict


def create_app(db_path: str | None = None) -> FastAPI:
    db_path = db_path or os.environ.get("CLOSELOOP_DB", "closeloop.db")
    store = Store(db_path)
    app = FastAPI(title="CloseLoop", version=__version__,
                  description="Month-end close on autopilot: upload a trial balance, get the full management pack.")
    app.state.store = store
    app.state.llm = get_provider()

    def ws_or_404(wid: str) -> dict:
        try:
            return store.get_workspace(wid)
        except NotFound:
            raise HTTPException(404, "Workspace not found") from None

    def check_period(p: str) -> str:
        if not (PERIOD_RX.match(p) or DATE_RX.match(p)):
            raise HTTPException(422, "Period must look like YYYY-MM or YYYY-MM-DD")
        return p

    def custom_periods(wid: str) -> list[str]:
        return [p["period"] for p in store.list_periods(wid)]

    def load_frame(wid: str, period: str):
        ds = store.get_dataset(wid, period)
        if not ds:
            return None, None, None
        try:
            df, info = builder.read_any(ds["content"], ds["filename"], sheet=ds["info"].get("sheet"))
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        return df, info, ds

    def effective_recipe(wid: str, df, info) -> tuple[dict, list[dict], str | None]:
        prof = builder.profile(df)
        saved = store.get_recipe(wid)
        if saved:
            return saved["recipe"], prof, saved["brief"]
        return builder.suggest_recipe(prof, info), prof, None

    def make_custom_report(ws: dict, period: str | None, filters: list[dict] | None = None) -> dict:
        wid = ws["id"]
        periods = custom_periods(wid)
        if not periods:
            raise HTTPException(409, "Upload a file to build the first report.")
        period = period or periods[-1]
        if period not in periods:
            raise HTTPException(404, f"No data for {period}.")
        df, info, ds = load_frame(wid, period)
        recipe, _prof, _brief = effective_recipe(wid, df, info)
        options = builder.filter_options(df, recipe)
        valid = {o["column"] for o in options}
        active = [f for f in (filters or []) if f.get("column") in valid]
        recipe = {**recipe, "as_of": recipe.get("as_of") or info.get("as_of"),
                  "filters": [*(recipe.get("filters") or []), *active]}
        i = periods.index(period)
        prior_df = prior_label = None
        if i > 0:
            prior_df, _pi, pds = load_frame(wid, periods[i - 1])
            prior_label = period_label(periods[i - 1])
        try:
            res = builder.run(df, recipe, prior_df=prior_df, prior_label=prior_label)
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, f"Could not build the report: {exc}") from exc
        res["filter_options"] = options
        res["active_filters"] = active
        res["unfiltered_rows"] = int(len(df))
        checks = [{"key": f"q{n}", "label": q["label"], "status": q["status"], "detail": q.get("detail", ""), "items": []}
                  for n, q in enumerate(res.get("quality", []))]
        fails = sum(c["status"] == "fail" for c in checks)
        warns = sum(c["status"] == "warn" for c in checks)
        score = max(0, 100 - 25 * fails - 8 * warns)
        grade = "Ready to publish" if score >= 90 else "Nearly there" if score >= 70 else "Needs review"
        return {**res, "kind": "custom", "period": period, "period_label": period_label(period), "periods": periods,
                "source": {"filename": ds["filename"], "uploaded_at": ds["uploaded_at"], "sheet": info.get("sheet"),
                           "sheets": info.get("sheets", [])},
                "workspace": {"name": ws["name"], "company_name": ws["settings"].get("company_name") or ws["name"],
                              "currency": ws["settings"].get("currency", "USD")},
                "comparatives": {"prior": periods[i - 1] if i else None, "prior_label": prior_label},
                "checks": checks, "checklist": [],
                "score": {"value": score, "grade": grade,
                          "components": [{"key": "data", "label": "Data quality checks", "weight": 100, "score": score / 100}]}}

    def make_rec_report(ws: dict, period: str | None) -> dict:
        wid = ws["id"]
        periods = [p["period"] for p in store.list_periods(wid)]
        if not periods:
            raise HTTPException(409, "Upload a bank statement and the GL cash export to reconcile.")
        period = period or periods[-1]
        if period not in periods:
            raise HTTPException(404, f"No data for {period}.")
        files = store.get_rec_files(wid, period)
        cur = ws["settings"].get("currency", "USD")
        co = ws["settings"].get("company_name") or ws["name"]
        base = {"kind": "bank_rec", "period": period, "period_label": period_label(period), "periods": periods,
                "workspace": {"name": ws["name"], "company_name": co, "currency": cur},
                "files": {k: {"filename": v["filename"], "uploaded_at": v["uploaded_at"]} for k, v in files.items()},
                "comparatives": {"prior": None, "prior_label": None}, "checklist": []}
        missing = [s for s in ("bank", "gl") if s not in files]
        if missing:
            what = "bank statement" if missing[0] == "bank" else "GL cash export"
            return {**base, "missing": missing, "kpis": [], "checks": [], "matches": [], "unmatched_bank": [],
                    "unmatched_gl": [], "statement": None,
                    "score": {"value": 0, "grade": "Waiting for data", "components": []},
                    "narrative": {"headline": f"{period_label(period)}: waiting for the {what}.", "bullets": [],
                                  "markdown": f"Waiting for the {what}."}}
        try:
            bank = recon.ingest_bank(files["bank"]["content"], files["bank"]["filename"])
            gl = recon.ingest_cash_gl(files["gl"]["content"], files["gl"]["filename"])
            res = recon.reconcile(bank, gl, period, currency=cur, company_name=co)
        except (IngestError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        notes = store.get_notes(wid, period)
        for item in res["unmatched_bank"] + res["unmatched_gl"]:
            item["review"] = notes.get(item["id"], {})
        k, st = res["kpis"], res["statement"]
        kpis = [
            {"key": "difference", "label": "Unexplained difference", "format": "money", "value": k["difference"],
             "prior": None, "delta": None, "delta_pct": None, "polarity": 0},
            {"key": "match_rate", "label": "Matched automatically", "format": "pct", "value": k["match_rate"],
             "prior": None, "delta": None, "delta_pct": None, "polarity": 1},
            {"key": "bank_closing", "label": "Bank balance", "format": "money", "value": st["bank_closing"],
             "prior": None, "delta": None, "delta_pct": None, "polarity": 0},
            {"key": "gl_closing", "label": "GL balance", "format": "money", "value": st["gl_closing"],
             "prior": None, "delta": None, "delta_pct": None, "polarity": 0},
            {"key": "reconciling", "label": "Reconciling items", "format": "count",
             "value": k["unmatched_bank_count"] + k["unmatched_gl_count"], "prior": None, "delta": None,
             "delta_pct": None, "polarity": -1},
            {"key": "outstanding", "label": "Outstanding payments", "format": "money",
             "value": st["less_outstanding_payments"], "prior": None, "delta": None, "delta_pct": None, "polarity": 0},
        ]
        reviewed = all(i["review"].get("text") for i in res["unmatched_bank"] + res["unmatched_gl"])
        checklist = [
            {"key": "items_reviewed", "label": "Every reconciling item has a review note", "auto": True, "done": reviewed},
            {"key": "zero_difference", "label": "No unexplained difference", "auto": True,
             "done": st["difference"] is not None and abs(st["difference"]) < 0.005},
            *[{"key": key, "label": label, "auto": False, "done": bool(store.get_checklist(wid, period).get(key))}
              for key, label in REC_CHECKLIST],
        ]
        return {**res, **base, "rec_kpis": k, "kpis": kpis, "checklist": checklist}

    # -------------------------------------------------------------- collections contest
    def collections_ws(wid: str) -> dict:
        ws = ws_or_404(wid)
        if ws["kind"] != "collections":
            raise HTTPException(422, "This is only for a collections contest workspace.")
        return ws

    def collections_as_of(info: dict, fname: str) -> str | None:
        """Pick the snapshot date from the file's as-of, else a YYYY-MM-DD in the filename."""
        a = str(info.get("as_of") or "")[:10]
        if DATE_RX.match(a):
            return a
        m = DATE_IN_NAME_RX.search(fname or "")
        if m and DATE_RX.match(m.group(1)):
            return m.group(1)
        return None

    def collections_snapshots(wid: str) -> tuple[list[tuple[str, object]], dict | None]:
        snaps: list[tuple[str, object]] = []
        info_latest: dict | None = None
        for ds in store.get_all_datasets(wid):
            try:
                df, info = builder.read_any(ds["content"], ds["filename"], sheet=ds["info"].get("sheet"))
            except IngestError:
                continue
            if df.empty:
                continue
            snaps.append((ds["period"], df))
            info_latest = info
        return snaps, info_latest

    def collections_mapping(wid: str, df, info) -> dict:
        saved = store.get_recipe(wid)
        if saved:
            return saved["recipe"]
        return contest.suggest_mapping(builder.profile(df), info)

    def upload_collections(wid: str, content: bytes, fname: str, period: str | None) -> dict:
        try:
            df, info = builder.read_any(content, fname)
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        if df.empty:
            raise HTTPException(422, "No data rows found in the file.")
        as_of = (check_period(period) if period else None) or collections_as_of(info, fname)
        warnings = [] if as_of else ["No snapshot date found in the file or filename; filed under today."]
        as_of = as_of or date.today().isoformat()
        store.save_dataset(wid, as_of, fname, content, info, int(len(df)), warnings)
        if store.get_recipe(wid) is None:
            store.save_recipe(wid, contest.suggest_mapping(builder.profile(df), info))
        return {"periods": [as_of], "rows": int(len(df)), "kind": "collections", "detected": None,
                "warnings": warnings, "column_map": {}, "unmapped_accounts": [], "sign_convention": None,
                "info": info, "mapping": store.get_recipe(wid)["recipe"], "roles": contest.ROLES,
                "workspace": store.get_workspace(wid)}

    def make_collections_report(ws: dict, period: str | None) -> dict:
        wid = ws["id"]
        snaps, info = collections_snapshots(wid)
        if not snaps:
            raise HTTPException(409, "Upload a daily SAP open-AR dump to start the contest.")
        by_date = dict(snaps)
        periods = sorted(by_date)
        period = period or periods[-1]
        if period not in by_date:
            raise HTTPException(404, f"No snapshot for {period}.")
        mapping = collections_mapping(wid, by_date[periods[-1]], info)
        try:
            res = contest.run(snaps, mapping, as_of=period)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        cur = ws["settings"].get("currency", "USD")
        co = ws["settings"].get("company_name") or ws["name"]
        checks = [{"key": f"note{i}", "label": n, "status": "warn", "detail": "", "items": []}
                  for i, n in enumerate(res.get("notes", []))]
        i = periods.index(period)
        prior = periods[i - 1] if i > 0 else None
        src = store.get_dataset(wid, period)
        return {**res, "period": period, "period_label": period_label(period), "periods": periods,
                "workspace": {"name": ws["name"], "company_name": co, "currency": cur},
                "comparatives": {"prior": prior, "prior_label": period_label(prior) if prior else None},
                "source": {"filename": src["filename"] if src else None,
                           "uploaded_at": src["uploaded_at"] if src else None},
                "checks": checks, "checklist": [], "mapping": mapping, "roles": contest.ROLES}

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
                if op not in ("in", "not in", "==", "!=", ">", "<", ">=", "<="):
                    raise HTTPException(422, f"unsupported filter op {op!r}")
                out.append({"column": str(f["column"]), "op": op, "value": f.get("value")})
        return out or None

    def make_report(wid: str, period: str | None, filters: list[dict] | None = None) -> dict:
        ws = ws_or_404(wid)
        if ws["kind"] == "custom":
            return make_custom_report(ws, period, filters)
        if ws["kind"] == "bank_rec":
            return make_rec_report(ws, period)
        if ws["kind"] == "collections":
            return make_collections_report(ws, period)
        if ws["kind"] in ("ar", "ap"):
            docs = store.get_docs(wid)
            if docs.empty:
                raise HTTPException(409, "Upload a file to build the first report.")
            period = period or ws["latest_period"]
            try:
                return build_subledger_report(
                    docs, period, kind=ws["kind"], settings=ws["settings"], notes=store.get_notes(wid, period),
                    checklist_state=store.get_checklist(wid, period),
                    ingest_warnings=store.period_warnings(wid, period), workspace_name=ws["name"])
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        lines = store.get_lines(wid)
        if lines.empty:
            raise HTTPException(409, "Upload a file to build the first report.")
        period = period or ws["latest_period"]
        try:
            return build_report(
                lines, period,
                settings=ws["settings"], overrides=store.get_overrides(wid),
                custom_kpis=store.list_kpis(wid), notes=store.get_notes(wid, period),
                checklist_state=store.get_checklist(wid, period),
                ingest_warnings=store.period_warnings(wid, period), workspace_name=ws["name"],
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    # ------------------------------------------------------------------ meta
    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/api/meta")
    def meta():
        return {
            "categories": [{"key": k, **v} for k, v in CATEGORIES.items()],
            "opex_subcategories": [{"key": k, "label": v} for k, v in OPEX_SUBCATEGORIES.items()],
            "checklist": [{"key": k, "label": lbl, "auto": a} for k, lbl, a in DEFAULT_CHECKLIST],
        }

    # ------------------------------------------------------------------ workspaces
    @app.get("/api/workspaces")
    def list_ws():
        return store.list_workspaces()

    @app.post("/api/workspaces", status_code=201)
    def create_ws(body: WorkspaceIn):
        return store.create_workspace(body.name, kind=body.kind)

    @app.get("/api/workspaces/{wid}")
    def get_ws(wid: str):
        return ws_or_404(wid)

    @app.patch("/api/workspaces/{wid}")
    def patch_ws(wid: str, body: WorkspacePatch):
        ws_or_404(wid)
        try:
            if body.kind:
                store.set_kind(wid, body.kind)
            return store.update_workspace(wid, body.name, body.settings)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/api/workspaces/{wid}", status_code=204)
    def delete_ws(wid: str):
        ws_or_404(wid)
        store.delete_workspace(wid)
        return Response(status_code=204)

    @app.post("/api/demo", status_code=201)
    def demo(kind: str = "ledger"):
        if kind == "ledger":
            ws = store.create_workspace(COMPANY, kind="ledger")
            store.save_lines(ws["id"], generate(), "demo-generator", [])
        elif kind == "bank_rec":
            from .sample_data import generate_bank_sample
            ws = store.create_workspace("Halcyon Cloud · Bank reconciliation (demo)", kind="bank_rec")
            bank, gl = generate_bank_sample()
            upload_rec(ws["id"], bank, "Bank_Statement_Nov-26.csv", None, "bank")
            upload_rec(ws["id"], gl, "GL_Cash_Nov-26.csv", None, "gl")
        elif kind == "custom":
            import tempfile

            from .sample_data import write_aging_samples
            ws = store.create_workspace("Customer aging (builder demo)", kind="custom")
            with tempfile.TemporaryDirectory() as tmp:
                for path in sorted(write_aging_samples(tmp), key=lambda p: ("Nov" in p.name, p.name)):
                    if path.name.startswith("Customer_Aging"):
                        upload_custom(ws["id"], path.read_bytes(), path.name, None, None)
            df, info, _ds = load_frame(ws["id"], custom_periods(ws["id"])[-1])
            prof = builder.profile(df)
            recipe, _notes = builder.parse_brief(DEMO_BRIEF, prof, builder.suggest_recipe(prof, info))
            store.save_recipe(ws["id"], recipe, DEMO_BRIEF)
        elif kind in ("ar", "ap"):
            name = "Halcyon Cloud · Receivables (demo)" if kind == "ar" else "Halcyon Cloud · Payables (demo)"
            ws = store.create_workspace(name, kind=kind)
            store.save_docs(ws["id"], register_snapshots(kind), "demo-generator", [])
        elif kind == "collections":
            from .sample_data import generate_collections
            ws = store.create_workspace("Halcyon Cloud · Collections contest (demo)", kind="collections")
            for day, df in generate_collections():
                buf = df.to_csv(index=False).encode("utf-8")
                upload_collections(ws["id"], buf, f"SAP_Open_AR_{day}.csv", day)
        else:
            raise HTTPException(422, "kind must be ledger, ar, ap, custom, bank_rec or collections")
        return store.get_workspace(ws["id"])

    @app.get("/api/portfolio")
    def portfolio():
        """One line per workspace: the 'overall reports' command centre."""
        out = []
        for ws in store.list_workspaces():
            if not ws["n_periods"]:
                out.append({"id": ws["id"], "name": ws["name"], "kind": ws["kind"], "empty": True})
                continue
            try:
                r = make_report(ws["id"], None)
            except HTTPException:
                continue
            out.append({"id": ws["id"], "name": ws["name"], "kind": r.get("kind", "ledger"), "period": r["period"],
                        "period_label": r["period_label"], "score": r["score"], "headline": r["narrative"]["headline"],
                        "currency": r["workspace"]["currency"], "kpis": r["kpis"][:4],
                        "alerts": sum(1 for c in r["checks"] if c["status"] in ("fail", "warn"))})
        return out

    @app.get("/api/group")
    def group():
        """Roll-up across workspaces: totals and a four-week net cash outlook per currency."""
        reports = []
        for ws in store.list_workspaces():
            if not ws["n_periods"]:
                continue
            try:
                reports.append(make_report(ws["id"], None))
            except HTTPException:
                continue
        return build_group(reports)

    # ------------------------------------------------------------------ data
    @app.post("/api/workspaces/{wid}/upload")
    async def upload(wid: str, file: UploadFile = File(...), period: str | None = Form(default=None),
                     side: str | None = Form(default=None)):
        ws = ws_or_404(wid)
        content = await file.read()
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "File is larger than 25 MB.")
        fname = file.filename or "upload.csv"
        if ws["kind"] == "collections":
            return upload_collections(wid, content, fname, period)
        if period:
            period = parse_period(period) or check_period(period)
        kind, reason = ws["kind"], None
        if kind == "custom":
            return upload_custom(wid, content, fname, period, None)
        if kind == "bank_rec":
            return upload_rec(wid, content, fname, period, side)
        try:
            if kind is None:
                try:
                    kind, reason = detect_kind(peek_headers(content, fname), fname)
                except IngestError:
                    kind = None
                if kind is None or (kind == "ledger" and not looks_like_ledger(content, fname)):
                    store.set_kind(wid, "custom")
                    return upload_custom(wid, content, fname, period,
                                         "Not a trial balance or invoice register, so opening it in the Report Builder")
                store.set_kind(wid, kind)
            if kind in ("ar", "ap"):
                try:
                    dres = ingest_docs(content, fname, period=period)
                except IngestError:
                    if ws["kind"] is not None:
                        raise
                    store.set_kind(wid, "custom")
                    return upload_custom(wid, content, fname, period,
                                         "Looks like a summary rather than an invoice list, so opening it in the Report Builder")
                saved = store.save_docs(wid, dres.docs, fname, dres.warnings)
                return {"periods": saved, "rows": int(len(dres.docs)), "column_map": dres.column_map, "kind": kind,
                        "detected": reason, "warnings": dres.warnings, "sign_convention": None,
                        "unmapped_accounts": [], "workspace": store.get_workspace(wid)}
            res = ingest_bytes(content, fname, period=period)
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        saved = store.save_lines(wid, res.lines, fname, res.warnings, res.column_map)
        lines = store.get_lines(wid)
        from .engine import prepare
        prep = prepare(lines, ws["settings"], store.get_overrides(wid))
        unmapped = sorted({c for c, m in prep.mapping.items() if m.category == "unmapped"})
        return {
            "periods": saved, "rows": int(len(res.lines)), "column_map": res.column_map, "kind": "ledger",
            "detected": reason,
            "warnings": res.warnings, "notes": getattr(res, "notes", []), "sign_convention": prep.sign_convention,
            "unmapped_accounts": unmapped, "workspace": store.get_workspace(wid),
        }

    def looks_like_ledger(content: bytes, fname: str) -> bool:
        try:
            ingest_bytes(content, fname)
            return True
        except IngestError:
            return False

    def guess_side(content: bytes, fname: str, wid: str, period: str | None) -> str:
        n = fname.lower()
        if re.search(r"bank|statement|stmt", n):
            return "bank"
        if re.search(r"\bgl\b|_gl|gl_|ledger|cash ?book|journal", n):
            return "gl"
        head = content[:4000].decode("utf-8", "ignore").lower()
        bank_hits = sum(w in head for w in ("money in", "money out", "withdrawal", "deposit", "narrative", "statement"))
        gl_hits = sum(w in head for w in ("journal", "account", "opening balance", "posting", "gl ", "ledger"))
        if bank_hits != gl_hits:
            return "bank" if bank_hits > gl_hits else "gl"
        have = store.get_rec_files(wid, period) if period else {}
        return "gl" if "bank" in have else "bank"

    def upload_rec(wid: str, content: bytes, fname: str, period: str | None, side: str | None) -> dict:
        if side not in (None, "", "bank", "gl"):
            raise HTTPException(422, "side must be bank or gl")
        side = side or guess_side(content, fname, wid, period)
        try:
            res = (recon.ingest_bank if side == "bank" else recon.ingest_cash_gl)(content, fname)
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not res.rows:
            raise HTTPException(422, "No transactions found in the file.")
        period = period or res.period
        store.save_rec_file(wid, period, side, fname, content, len(res.rows), res.warnings)
        have = store.get_rec_files(wid, period)
        return {"periods": [period], "rows": len(res.rows), "kind": "bank_rec", "side": side,
                "missing": [s for s in ("bank", "gl") if s not in have], "detected": None, "warnings": res.warnings,
                "column_map": res.column_map, "unmapped_accounts": [], "sign_convention": None,
                "workspace": store.get_workspace(wid)}

    def upload_custom(wid: str, content: bytes, fname: str, period: str | None, reason: str | None) -> dict:
        try:
            df, info = builder.read_any(content, fname)
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        if df.empty:
            raise HTTPException(422, "No data rows found in the file.")
        as_of = info.get("as_of")
        period = period or (as_of[:7] if as_of else None) or parse_period(fname)
        warnings = [] if period else ["No date found in the title or filename; filed under this month."]
        period = period or date.today().strftime("%Y-%m")
        store.save_dataset(wid, period, fname, content, info, int(len(df)), warnings)
        prof = builder.profile(df)
        return {"periods": [period], "rows": int(len(df)), "kind": "custom", "detected": reason, "warnings": warnings,
                "column_map": {}, "unmapped_accounts": [], "sign_convention": None, "info": info,
                "profile": prof, "has_recipe": store.get_recipe(wid) is not None,
                "workspace": store.get_workspace(wid)}

    # ------------------------------------------------------------------ report builder
    def custom_ws(wid: str) -> dict:
        ws = ws_or_404(wid)
        if ws["kind"] != "custom":
            raise HTTPException(422, "The Report Builder is for 'Any file' workspaces.")
        return ws

    @app.get("/api/workspaces/{wid}/builder")
    def builder_state(wid: str, period: str | None = None):
        custom_ws(wid)
        periods = custom_periods(wid)
        if not periods:
            raise HTTPException(409, "Upload a file first.")
        period = check_period(period) if period else periods[-1]
        df, info, ds = load_frame(wid, period)
        if df is None:
            raise HTTPException(404, f"No data for {period}.")
        recipe, prof, brief = effective_recipe(wid, df, info)
        return {"period": period, "filename": ds["filename"], "info": info, "profile": prof, "recipe": recipe,
                "brief": brief, "saved": store.get_recipe(wid) is not None, "roles": builder.ROLES}

    @app.put("/api/workspaces/{wid}/builder/recipe")
    def builder_recipe(wid: str, body: RecipeIn):
        custom_ws(wid)
        periods = custom_periods(wid)
        if not periods:
            raise HTTPException(409, "Upload a file first.")
        df, info, _ds = load_frame(wid, periods[-1])
        prof = builder.profile(df)
        if body.reset:
            recipe, brief = builder.suggest_recipe(prof, info), None
        else:
            saved = store.get_recipe(wid)
            recipe = body.recipe or (saved["recipe"] if saved else builder.suggest_recipe(prof, info))
            brief = body.brief if body.brief is not None else (saved["brief"] if saved else None)
        notes: list[str] = []
        if body.brief:
            recipe, notes = builder.parse_brief(body.brief, prof, recipe)
        bad = [c for c in recipe.get("columns", {}) if c not in set(df.columns)]
        if bad:
            raise HTTPException(422, f"Unknown column(s): {', '.join(bad[:5])}")
        store.save_recipe(wid, recipe, brief)
        return {"recipe": recipe, "notes": notes}

    @app.get("/api/workspaces/{wid}/periods")
    def periods(wid: str):
        ws_or_404(wid)
        return store.list_periods(wid)

    @app.delete("/api/workspaces/{wid}/periods/{period}", status_code=204)
    def delete_period(wid: str, period: str):
        ws_or_404(wid)
        try:
            store.delete_period(wid, check_period(period))
        except NotFound:
            raise HTTPException(404, "Period not found") from None
        return Response(status_code=204)

    @app.get("/api/workspaces/{wid}/collections/mapping")
    def get_collections_mapping(wid: str):
        collections_ws(wid)
        snaps, info = collections_snapshots(wid)
        if not snaps:
            raise HTTPException(409, "Upload a daily SAP open-AR dump first.")
        latest = dict(snaps)[sorted(dict(snaps))[-1]]
        saved = store.get_recipe(wid)
        mapping = saved["recipe"] if saved else contest.suggest_mapping(builder.profile(latest), info)
        return {"mapping": mapping, "roles": contest.ROLES, "profile": builder.profile(latest),
                "columns": list(latest.columns), "saved": saved is not None,
                "preview": contest.preview(latest, mapping)}

    @app.put("/api/workspaces/{wid}/collections/mapping")
    def put_collections_mapping(wid: str, body: CollMappingIn):
        collections_ws(wid)
        m = body.mapping or {}
        if not m.get("analyst"):
            raise HTTPException(422, "Map the analyst column first so the app knows who to credit.")
        snaps, _info = collections_snapshots(wid)
        store.save_recipe(wid, m)
        preview = contest.preview(dict(snaps)[sorted(dict(snaps))[-1]], m) if snaps else None
        return {"mapping": m, "preview": preview}

    # ------------------------------------------------------------------ report
    @app.get("/api/workspaces/{wid}/report")
    def report(wid: str, period: str | None = None, filters: str | None = None):
        return make_report(wid, check_period(period) if period else None, parse_filters(filters))

    @app.get("/api/workspaces/{wid}/export.xlsx")
    def export_xlsx(wid: str, period: str | None = None, filters: str | None = None):
        p = check_period(period) if period else None
        if ws_or_404(wid)["kind"] == "bank_rec":
            r = make_report(wid, p)
            if r.get("missing"):
                raise HTTPException(409, "Upload both files before exporting.")
            return Response(rec_excel(r), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f'attachment; filename="bank_rec_{r["period"]}.xlsx"'})
        if ws_or_404(wid)["kind"] == "custom":
            r = make_report(wid, p, parse_filters(filters))
            data = builder.to_excel(r, r["workspace"]["company_name"])
            name = re.sub(r"[^A-Za-z0-9]+", "_", r.get("title") or "report").strip("_") or "report"
            return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f'attachment; filename="{name}_{r["period"]}.xlsx"'})
        if ws_or_404(wid)["kind"] == "collections":
            r = make_report(wid, p)
            data = contest.to_excel(r, r["workspace"]["company_name"])
            return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f'attachment; filename="collections_{r["period"]}.xlsx"'})
        r = make_report(wid, p)
        name = re.sub(r"[^A-Za-z0-9]+", "_", r["workspace"]["name"]).strip("_") or "report"
        return Response(to_excel(r), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}_{r["period"]}_close_pack.xlsx"'})

    @app.get("/api/workspaces/{wid}/export.html", response_class=HTMLResponse)
    def export_html(wid: str, period: str | None = None, filters: str | None = None):
        p = check_period(period) if period else None
        if ws_or_404(wid)["kind"] == "custom":
            r = make_report(wid, p, parse_filters(filters))
            return markdown_html(assistant.memo_offline(r), f"{r.get('title') or r['workspace']['name']} — {r['period_label']}")
        if ws_or_404(wid)["kind"] in ("bank_rec", "collections"):
            r = make_report(wid, p)
            return markdown_html(assistant.memo_offline(r), f"{r.get('title') or r['workspace']['name']} — {r['period_label']}")
        return to_html(make_report(wid, p))

    # ------------------------------------------------------------------ enhance
    @app.get("/api/workspaces/{wid}/accounts")
    def accounts(wid: str):
        ws = ws_or_404(wid)
        if ws["kind"] in ("ar", "ap"):
            return []
        lines = store.get_lines(wid)
        if lines.empty:
            return []
        from .engine import prepare
        prep = prepare(lines, ws["settings"], store.get_overrides(wid))
        names = lines.sort_values("period").groupby("account_code")["account_name"].last()
        return [{"code": c, "name": names[c], **m.to_dict(),
                 "category_label": CATEGORIES[m.category]["label"]}
                for c, m in sorted(prep.mapping.items(), key=lambda kv: (CATEGORIES[kv[1].category]["order"], kv[0]))]

    @app.put("/api/workspaces/{wid}/mapping/{code}")
    def set_mapping(wid: str, code: str, body: MappingIn):
        ws_or_404(wid)
        if body.category is not None:
            try:
                validate_category(body.category, body.subcategory)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        store.set_override(wid, code, body.category, body.subcategory)
        return {"ok": True}

    @app.get("/api/workspaces/{wid}/kpis")
    def kpis(wid: str):
        ws_or_404(wid)
        return store.list_kpis(wid)

    @app.post("/api/workspaces/{wid}/kpis", status_code=201)
    def add_kpi(wid: str, body: KpiIn):
        ws_or_404(wid)
        try:
            parse(body.formula)
        except FormulaError as exc:
            raise HTTPException(422, str(exc)) from exc
        return store.add_kpi(wid, body.name, body.formula, body.format, body.polarity)

    @app.delete("/api/workspaces/{wid}/kpis/{kid}", status_code=204)
    def delete_kpi(wid: str, kid: int):
        ws_or_404(wid)
        try:
            store.delete_kpi(wid, kid)
        except NotFound:
            raise HTTPException(404, "KPI not found") from None
        return Response(status_code=204)

    @app.put("/api/workspaces/{wid}/notes/{period}/{code}")
    def set_note(wid: str, period: str, code: str, body: NoteIn):
        ws_or_404(wid)
        store.set_note(wid, check_period(period), code, body.text, body.author)
        return {"ok": True}

    @app.put("/api/workspaces/{wid}/checklist/{period}/{key}")
    def set_checklist(wid: str, period: str, key: str, body: ChecklistIn):
        ws = ws_or_404(wid)
        if ws["kind"] == "bank_rec":
            valid = {k for k, _ in REC_CHECKLIST}
        else:
            items = CHECKLISTS[ws["kind"]] if ws["kind"] in ("ar", "ap") else DEFAULT_CHECKLIST
            valid = {k for k, _, auto in items if not auto}
        if key not in valid:
            raise HTTPException(422, "Unknown or automatic checklist item")
        store.set_checklist(wid, check_period(period), key, body.done)
        return {"ok": True}

    # ------------------------------------------------------------------ bring-your-own report
    def ledger_ws(wid: str) -> dict:
        ws = ws_or_404(wid)
        if ws["kind"] in ("ar", "ap", "custom", "bank_rec"):
            raise HTTPException(422, "Report templates are available for trial balance / GL workspaces.")
        return ws

    def render_template(wid: str, period: str | None) -> dict:
        spec = store.get_template(wid)
        if not spec:
            raise HTTPException(404, "No report template uploaded yet.")
        return tpl.render(spec, make_report(wid, period))

    @app.post("/api/workspaces/{wid}/template")
    async def upload_template(wid: str, file: UploadFile = File(...)):
        ledger_ws(wid)
        lines = store.get_lines(wid)
        if lines.empty:
            raise HTTPException(409, "Upload ledger data first, then your report.")
        content = await file.read()
        accounts = lines.sort_values("period").groupby("account_code")["account_name"].last().to_dict()
        try:
            spec = tpl.learn(content, file.filename or "report.xlsx", accounts)
        except IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
        periods = sorted(lines["period"].unique())
        if spec["period"] in periods:
            spec = tpl.calibrate(spec, make_report(wid, spec["period"]))
        spec["name"] = re.sub(r"\.[A-Za-z0-9]+$", "", file.filename or "My report").replace("_", " ")
        store.save_template(wid, spec["name"], spec)
        return render_template(wid, None)

    @app.get("/api/workspaces/{wid}/template")
    def get_template(wid: str, period: str | None = None):
        ledger_ws(wid)
        return render_template(wid, check_period(period) if period else None)

    @app.put("/api/workspaces/{wid}/template/rows/{idx}")
    def bind_row(wid: str, idx: int, body: BindingIn):
        ledger_ws(wid)
        spec = store.get_template(wid)
        if not spec:
            raise HTTPException(404, "No report template uploaded yet.")
        if not 0 <= idx < len(spec["rows"]):
            raise HTTPException(404, "Row not found")
        if body.type == "formula":
            try:
                parse(body.key or "")
            except FormulaError as exc:
                raise HTTPException(422, str(exc)) from exc
        b = {"type": body.type}
        if body.type != "none":
            b["key"] = body.key
        if body.pct:
            b["pct"] = True
        row = spec["rows"][idx]
        row["binding"], row["confidence"] = b, 1.0 if body.type != "none" else 0.0
        if row["kind"] == "header" and body.type != "none":
            row["kind"] = "line"
        meta = {k: spec.pop(k) for k in ("name", "created_at") if k in spec}
        store.save_template(wid, meta.get("name", spec["source"]), spec)
        return render_template(wid, None)

    @app.delete("/api/workspaces/{wid}/template", status_code=204)
    def delete_template(wid: str):
        ledger_ws(wid)
        store.delete_template(wid)
        return Response(status_code=204)

    @app.get("/api/workspaces/{wid}/template/export.xlsx")
    def export_template(wid: str, period: str | None = None):
        ws = ledger_ws(wid)
        rendered = render_template(wid, check_period(period) if period else None)
        data = tpl.to_excel(rendered, ws["settings"].get("company_name") or ws["name"])
        name = re.sub(r"[^A-Za-z0-9]+", "_", rendered["name"]).strip("_") or "report"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}_{rendered["period"]}.xlsx"'})

    # ------------------------------------------------------------------ assistant
    @app.get("/api/ai/status")
    def ai_status():
        p = app.state.llm
        return {"enabled": p is not None, "provider": getattr(p, "kind", None), "model": getattr(p, "name", None),
                "grounded": True}

    @app.post("/api/workspaces/{wid}/ask")
    def ask_endpoint(wid: str, body: AskIn):
        r = make_report(wid, check_period(body.period) if body.period else None)
        return assistant.ask(body.question, r, app.state.llm)

    @app.get("/api/workspaces/{wid}/memo")
    def memo_endpoint(wid: str, period: str | None = None):
        r = make_report(wid, check_period(period) if period else None)
        return assistant.memo(r, app.state.llm)

    @app.get("/api/workspaces/{wid}/audit")
    def audit(wid: str):
        ws_or_404(wid)
        return store.audit_log(wid)

    # ------------------------------------------------------------------ web
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
