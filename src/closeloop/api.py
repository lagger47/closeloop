"""HTTP API + static web app."""

from __future__ import annotations

import os
import re
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, assistant
from . import template as tpl
from .engine import DEFAULT_CHECKLIST, build_report
from .export import to_excel, to_html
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
PERIOD_RX = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str | None = Field(default=None, pattern="^(ledger|ar|ap)$")


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    settings: dict | None = None
    kind: str | None = Field(default=None, pattern="^(ledger|ar|ap)$")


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


class ChecklistIn(BaseModel):
    done: bool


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
        if not PERIOD_RX.match(p):
            raise HTTPException(422, "Period must look like YYYY-MM")
        return p

    def make_report(wid: str, period: str | None) -> dict:
        ws = ws_or_404(wid)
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
        elif kind in ("ar", "ap"):
            name = "Halcyon Cloud · Receivables (demo)" if kind == "ar" else "Halcyon Cloud · Payables (demo)"
            ws = store.create_workspace(name, kind=kind)
            store.save_docs(ws["id"], register_snapshots(kind), "demo-generator", [])
        else:
            raise HTTPException(422, "kind must be ledger, ar or ap")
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
    async def upload(wid: str, file: UploadFile = File(...), period: str | None = Form(default=None)):
        ws = ws_or_404(wid)
        content = await file.read()
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "File is larger than 25 MB.")
        if period:
            period = parse_period(period) or check_period(period)
        fname = file.filename or "upload.csv"
        kind, reason = ws["kind"], None
        try:
            if kind is None:
                kind, reason = detect_kind(peek_headers(content, fname), fname)
                store.set_kind(wid, kind)
            if kind in ("ar", "ap"):
                dres = ingest_docs(content, fname, period=period)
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
            "warnings": res.warnings, "sign_convention": prep.sign_convention,
            "unmapped_accounts": unmapped, "workspace": store.get_workspace(wid),
        }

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

    # ------------------------------------------------------------------ report
    @app.get("/api/workspaces/{wid}/report")
    def report(wid: str, period: str | None = None):
        return make_report(wid, check_period(period) if period else None)

    @app.get("/api/workspaces/{wid}/export.xlsx")
    def export_xlsx(wid: str, period: str | None = None):
        r = make_report(wid, check_period(period) if period else None)
        name = re.sub(r"[^A-Za-z0-9]+", "_", r["workspace"]["name"]).strip("_") or "report"
        return Response(to_excel(r), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}_{r["period"]}_close_pack.xlsx"'})

    @app.get("/api/workspaces/{wid}/export.html", response_class=HTMLResponse)
    def export_html(wid: str, period: str | None = None):
        return to_html(make_report(wid, check_period(period) if period else None))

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
        items = CHECKLISTS[ws["kind"]] if ws["kind"] in ("ar", "ap") else DEFAULT_CHECKLIST
        valid = {k for k, _, auto in items if not auto}
        if key not in valid:
            raise HTTPException(422, "Unknown or automatic checklist item")
        store.set_checklist(wid, check_period(period), key, body.done)
        return {"ok": True}

    # ------------------------------------------------------------------ bring-your-own report
    def ledger_ws(wid: str) -> dict:
        ws = ws_or_404(wid)
        if ws["kind"] in ("ar", "ap"):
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
