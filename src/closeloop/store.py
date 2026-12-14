"""SQLite persistence. One file, zero setup, safe to back up.

A *workspace* is a reusable report template: it remembers the ledger history,
the column layout of the first upload, account-mapping overrides, custom KPIs,
variance commentary, checklist progress and an audit trail. Each month the user
only uploads the new file.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import pandas as pd

from .engine import DEFAULT_SETTINGS
from .ingest import LINE_COLUMNS

KINDS = ("ledger", "ar", "ap", "custom", "bank_rec", "collections")

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL,
    settings TEXT NOT NULL DEFAULT '{}', column_map TEXT
);
CREATE TABLE IF NOT EXISTS lines (
    workspace_id TEXT NOT NULL, period TEXT NOT NULL, account_code TEXT NOT NULL,
    account_name TEXT, department TEXT NOT NULL DEFAULT '', amount REAL NOT NULL, budget REAL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_lines_ws_period ON lines(workspace_id, period);
CREATE TABLE IF NOT EXISTS docs (
    workspace_id TEXT NOT NULL, period TEXT NOT NULL, counterparty TEXT NOT NULL, doc_no TEXT,
    doc_date TEXT, due_date TEXT, amount REAL NOT NULL, open_amount REAL, paid_date TEXT,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_docs_ws_period ON docs(workspace_id, period);
CREATE TABLE IF NOT EXISTS templates (
    workspace_id TEXT PRIMARY KEY, name TEXT, spec TEXT NOT NULL, created_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS datasets (
    workspace_id TEXT NOT NULL, period TEXT NOT NULL, filename TEXT NOT NULL, content BLOB NOT NULL,
    info TEXT, uploaded_at TEXT NOT NULL, PRIMARY KEY (workspace_id, period),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS rec_files (
    workspace_id TEXT NOT NULL, period TEXT NOT NULL, side TEXT NOT NULL, filename TEXT NOT NULL,
    content BLOB NOT NULL, uploaded_at TEXT NOT NULL, PRIMARY KEY (workspace_id, period, side),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS recipes (
    workspace_id TEXT PRIMARY KEY, recipe TEXT NOT NULL, brief TEXT, updated_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL, period TEXT NOT NULL,
    filename TEXT, uploaded_at TEXT NOT NULL, row_count INTEGER, warnings TEXT,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS mapping_overrides (
    workspace_id TEXT NOT NULL, account_code TEXT NOT NULL, category TEXT NOT NULL, subcategory TEXT,
    PRIMARY KEY (workspace_id, account_code),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS custom_kpis (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL, name TEXT NOT NULL,
    formula TEXT NOT NULL, format TEXT NOT NULL DEFAULT 'number', polarity INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS notes (
    workspace_id TEXT NOT NULL, period TEXT NOT NULL, account_code TEXT NOT NULL,
    text TEXT NOT NULL, author TEXT, updated_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, period, account_code),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS checklist (
    workspace_id TEXT NOT NULL, period TEXT NOT NULL, task_key TEXT NOT NULL, done INTEGER NOT NULL,
    updated_at TEXT NOT NULL, PRIMARY KEY (workspace_id, period, task_key),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL, ts TEXT NOT NULL,
    action TEXT NOT NULL, detail TEXT,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class NotFound(KeyError):
    pass


class Store:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(workspaces)")}
        self._conn.executescript(
            "DROP VIEW IF EXISTS ws_periods; CREATE VIEW ws_periods AS "
            "SELECT workspace_id, period FROM lines UNION SELECT workspace_id, period FROM docs "
            "UNION SELECT workspace_id, period FROM datasets UNION SELECT workspace_id, period FROM rec_files;")
        if "kind" not in cols:  # migrate v1 databases
            self._conn.execute("ALTER TABLE workspaces ADD COLUMN kind TEXT")
            self._conn.commit()

    @contextmanager
    def tx(self):
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------- workspaces
    def create_workspace(self, name: str, settings: dict | None = None, kind: str | None = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("Workspace name is required.")
        wid = uuid.uuid4().hex[:12]
        st = {**DEFAULT_SETTINGS, "company_name": name, **(settings or {})}
        with self.tx() as c:
            if kind not in (None, *KINDS):
                raise ValueError("Workspace type must be one of: " + ", ".join(KINDS) + ".")
            c.execute("INSERT INTO workspaces (id, name, created_at, settings, kind) VALUES (?,?,?,?,?)",
                      (wid, name, _now(), json.dumps(st), kind))
            self._audit(c, wid, "workspace.created", name)
        return self.get_workspace(wid)

    def list_workspaces(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT w.*, (SELECT COUNT(DISTINCT period) FROM ws_periods l WHERE l.workspace_id = w.id) AS n_periods,
                          (SELECT MAX(period) FROM ws_periods l WHERE l.workspace_id = w.id) AS latest_period
                   FROM workspaces w ORDER BY created_at DESC"""
            ).fetchall()
        return [self._ws(r) for r in rows]

    def get_workspace(self, wid: str) -> dict:
        with self._lock:
            r = self._conn.execute(
                """SELECT w.*, (SELECT COUNT(DISTINCT period) FROM ws_periods l WHERE l.workspace_id = w.id) AS n_periods,
                          (SELECT MAX(period) FROM ws_periods l WHERE l.workspace_id = w.id) AS latest_period
                   FROM workspaces w WHERE id = ?""", (wid,)).fetchone()
        if not r:
            raise NotFound(wid)
        return self._ws(r)

    @staticmethod
    def _ws(r: sqlite3.Row) -> dict:
        return {"id": r["id"], "name": r["name"], "created_at": r["created_at"],
                "settings": {**DEFAULT_SETTINGS, **json.loads(r["settings"] or "{}")},
                "column_map": json.loads(r["column_map"]) if r["column_map"] else None,
                "n_periods": r["n_periods"], "latest_period": r["latest_period"], "kind": r["kind"]}

    def set_kind(self, wid: str, kind: str) -> None:
        if kind not in KINDS:
            raise ValueError("Workspace type must be one of: " + ", ".join(KINDS) + ".")
        with self.tx() as c:
            c.execute("UPDATE workspaces SET kind = ? WHERE id = ?", (kind, wid))
            self._audit(c, wid, "workspace.type", kind)

    def update_workspace(self, wid: str, name: str | None = None, settings: dict | None = None) -> dict:
        ws = self.get_workspace(wid)
        with self.tx() as c:
            if name is not None and name.strip():
                c.execute("UPDATE workspaces SET name = ? WHERE id = ?", (name.strip(), wid))
            if settings:
                unknown = set(settings) - set(DEFAULT_SETTINGS)
                if unknown:
                    raise ValueError(f"Unknown setting(s): {', '.join(sorted(unknown))}")
                merged = {**ws["settings"], **settings}
                c.execute("UPDATE workspaces SET settings = ? WHERE id = ?", (json.dumps(merged), wid))
                self._audit(c, wid, "settings.updated", json.dumps(settings))
        return self.get_workspace(wid)

    def delete_workspace(self, wid: str) -> None:
        self.get_workspace(wid)
        with self.tx() as c:
            c.execute("DELETE FROM workspaces WHERE id = ?", (wid,))

    # ------------------------------------------------------------- data
    def save_lines(self, wid: str, lines: pd.DataFrame, filename: str, warnings: list[str],
                   column_map: dict | None = None) -> list[str]:
        """Replace data for every period present in ``lines`` (re-uploading a month
        is a correction, not a duplicate)."""
        ws = self.get_workspace(wid)
        periods = sorted(lines["period"].unique().tolist())
        recs = [
            (wid, r.period, str(r.account_code), "" if pd.isna(r.account_name) else str(r.account_name),
             "" if pd.isna(r.department) else str(r.department), float(r.amount),
             None if pd.isna(r.budget) else float(r.budget))
            for r in lines[LINE_COLUMNS].itertuples(index=False)
        ]
        with self.tx() as c:
            for p in periods:
                replaced = c.execute("DELETE FROM lines WHERE workspace_id = ? AND period = ?", (wid, p)).rowcount
                n = int((lines["period"] == p).sum())
                c.execute("INSERT INTO uploads (workspace_id, period, filename, uploaded_at, row_count, warnings) "
                          "VALUES (?,?,?,?,?,?)", (wid, p, filename, _now(), n, json.dumps(warnings)))
                self._audit(c, wid, "period.replaced" if replaced else "period.loaded", f"{p} from {filename} ({n} rows)")
            c.executemany("INSERT INTO lines VALUES (?,?,?,?,?,?,?)", recs)
            if column_map and not ws["column_map"]:
                c.execute("UPDATE workspaces SET column_map = ? WHERE id = ?", (json.dumps(column_map), wid))
        return periods

    def get_lines(self, wid: str) -> pd.DataFrame:
        self.get_workspace(wid)
        with self._lock:
            df = pd.read_sql_query(
                "SELECT period, account_code, account_name, department, amount, budget FROM lines "
                "WHERE workspace_id = ? ORDER BY period, account_code", self._conn, params=(wid,))
        df["budget"] = df["budget"].astype("float64")
        return df

    def save_docs(self, wid: str, docs: pd.DataFrame, filename: str, warnings: list[str]) -> list[str]:
        self.get_workspace(wid)
        periods = sorted(docs["period"].unique().tolist())

        def d(x):
            return None if x is None or (isinstance(x, float) and pd.isna(x)) else str(x)[:10]

        def f(x):
            return None if x is None or pd.isna(x) else float(x)

        recs = [(wid, r.period, str(r.counterparty), "" if pd.isna(r.doc_no) else str(r.doc_no), d(r.doc_date),
                 d(r.due_date), float(r.amount), f(r.open_amount), d(r.paid_date)) for r in docs.itertuples(index=False)]
        with self.tx() as c:
            for p in periods:
                replaced = c.execute("DELETE FROM docs WHERE workspace_id = ? AND period = ?", (wid, p)).rowcount
                n = int((docs["period"] == p).sum())
                c.execute("INSERT INTO uploads (workspace_id, period, filename, uploaded_at, row_count, warnings) "
                          "VALUES (?,?,?,?,?,?)", (wid, p, filename, _now(), n, json.dumps(warnings)))
                self._audit(c, wid, "period.replaced" if replaced else "period.loaded", f"{p} from {filename} ({n} rows)")
            c.executemany("INSERT INTO docs VALUES (?,?,?,?,?,?,?,?,?)", recs)
        return periods

    def get_docs(self, wid: str) -> pd.DataFrame:
        from datetime import date as _date

        self.get_workspace(wid)
        with self._lock:
            df = pd.read_sql_query("SELECT period, counterparty, doc_no, doc_date, due_date, amount, open_amount, paid_date "
                                   "FROM docs WHERE workspace_id = ? ORDER BY period, doc_date", self._conn, params=(wid,))
        for c in ("doc_date", "due_date", "paid_date"):
            df[c] = df[c].map(lambda x: _date.fromisoformat(x) if isinstance(x, str) and x else None).astype(object)
        df["open_amount"] = df["open_amount"].astype("float64")
        return df

    # ------------------------------------------------------------- report builder datasets
    def save_dataset(self, wid: str, period: str, filename: str, content: bytes, info: dict, rows: int,
                     warnings: list[str]) -> None:
        """Keep the raw file: the builder re-reads it whenever the recipe changes."""
        self.get_workspace(wid)
        with self.tx() as c:
            replaced = c.execute("DELETE FROM datasets WHERE workspace_id = ? AND period = ?", (wid, period)).rowcount
            c.execute("INSERT INTO datasets VALUES (?,?,?,?,?,?)",
                      (wid, period, filename, content, json.dumps(info, default=str), _now()))
            c.execute("INSERT INTO uploads (workspace_id, period, filename, uploaded_at, row_count, warnings) "
                      "VALUES (?,?,?,?,?,?)", (wid, period, filename, _now(), rows, json.dumps(warnings)))
            self._audit(c, wid, "period.replaced" if replaced else "period.loaded", f"{period} from {filename} ({rows} rows)")

    def get_dataset(self, wid: str, period: str) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM datasets WHERE workspace_id = ? AND period = ?", (wid, period)).fetchone()
        if not r:
            return None
        return {"period": r["period"], "filename": r["filename"], "content": bytes(r["content"]),
                "info": json.loads(r["info"] or "{}"), "uploaded_at": r["uploaded_at"]}

    def get_all_datasets(self, wid: str) -> list[dict]:
        """Every stored dataset for a workspace, oldest period first (used by the daily contest)."""
        self.get_workspace(wid)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM datasets WHERE workspace_id = ? ORDER BY period", (wid,)).fetchall()
        return [{"period": r["period"], "filename": r["filename"], "content": bytes(r["content"]),
                 "info": json.loads(r["info"] or "{}"), "uploaded_at": r["uploaded_at"]} for r in rows]

    def save_rec_file(self, wid: str, period: str, side: str, filename: str, content: bytes, rows: int,
                      warnings: list[str]) -> None:
        """Bank reconciliation inputs: one bank statement and one GL cash file per period."""
        if side not in ("bank", "gl"):
            raise ValueError("side must be bank or gl")
        self.get_workspace(wid)
        with self.tx() as c:
            replaced = c.execute("DELETE FROM rec_files WHERE workspace_id = ? AND period = ? AND side = ?",
                                 (wid, period, side)).rowcount
            c.execute("INSERT INTO rec_files VALUES (?,?,?,?,?,?)", (wid, period, side, filename, content, _now()))
            c.execute("INSERT INTO uploads (workspace_id, period, filename, uploaded_at, row_count, warnings) "
                      "VALUES (?,?,?,?,?,?)", (wid, period, filename, _now(), rows, json.dumps(warnings)))
            label = "bank statement" if side == "bank" else "GL cash"
            self._audit(c, wid, "period.replaced" if replaced else "period.loaded", f"{period} {label} from {filename} ({rows} rows)")

    def get_rec_files(self, wid: str, period: str) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM rec_files WHERE workspace_id = ? AND period = ?", (wid, period)).fetchall()
        return {r["side"]: {"filename": r["filename"], "content": bytes(r["content"]), "uploaded_at": r["uploaded_at"]}
                for r in rows}

    def save_recipe(self, wid: str, recipe: dict, brief: str | None = None) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO recipes VALUES (?,?,?,?)", (wid, json.dumps(recipe), brief, _now()))
            self._audit(c, wid, "recipe.saved", (brief or "")[:200])

    def get_recipe(self, wid: str) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT recipe, brief, updated_at FROM recipes WHERE workspace_id = ?", (wid,)).fetchone()
        return None if not r else {"recipe": json.loads(r["recipe"]), "brief": r["brief"], "updated_at": r["updated_at"]}

    # ------------------------------------------------------------- templates
    def save_template(self, wid: str, name: str, spec: dict) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO templates VALUES (?,?,?,?)", (wid, name, json.dumps(spec), _now()))
            self._audit(c, wid, "template.saved", name)

    def get_template(self, wid: str) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT name, spec, created_at FROM templates WHERE workspace_id = ?", (wid,)).fetchone()
        return None if not r else {"name": r["name"], "created_at": r["created_at"], **json.loads(r["spec"])}

    def delete_template(self, wid: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM templates WHERE workspace_id = ?", (wid,))
            self._audit(c, wid, "template.deleted", "")

    def list_periods(self, wid: str) -> list[dict]:
        self.get_workspace(wid)
        with self._lock:
            rows = self._conn.execute(
                """SELECT u.period, u.filename, u.uploaded_at, u.row_count, u.warnings FROM uploads u
                   JOIN (SELECT period, MAX(id) AS mid FROM uploads WHERE workspace_id = ? GROUP BY period) x
                     ON u.id = x.mid
                   WHERE u.period IN (SELECT DISTINCT period FROM ws_periods WHERE workspace_id = ?)
                   ORDER BY u.period""", (wid, wid)).fetchall()
        return [{"period": r["period"], "filename": r["filename"], "uploaded_at": r["uploaded_at"],
                 "row_count": r["row_count"], "warnings": json.loads(r["warnings"] or "[]")} for r in rows]

    def period_warnings(self, wid: str, period: str) -> list[str]:
        for p in self.list_periods(wid):
            if p["period"] == period:
                return p["warnings"]
        return []

    def delete_period(self, wid: str, period: str) -> None:
        with self.tx() as c:
            n = c.execute("DELETE FROM lines WHERE workspace_id = ? AND period = ?", (wid, period)).rowcount
            n += c.execute("DELETE FROM docs WHERE workspace_id = ? AND period = ?", (wid, period)).rowcount
            n += c.execute("DELETE FROM datasets WHERE workspace_id = ? AND period = ?", (wid, period)).rowcount
            n += c.execute("DELETE FROM rec_files WHERE workspace_id = ? AND period = ?", (wid, period)).rowcount
            if not n:
                raise NotFound(period)
            self._audit(c, wid, "period.deleted", period)

    # ------------------------------------------------------------- mapping
    def get_overrides(self, wid: str) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM mapping_overrides WHERE workspace_id = ?", (wid,)).fetchall()
        return {r["account_code"]: {"category": r["category"], "subcategory": r["subcategory"]} for r in rows}

    def set_override(self, wid: str, code: str, category: str | None, subcategory: str | None = None) -> None:
        self.get_workspace(wid)
        with self.tx() as c:
            if category is None:
                c.execute("DELETE FROM mapping_overrides WHERE workspace_id = ? AND account_code = ?", (wid, code))
                self._audit(c, wid, "mapping.reset", code)
            else:
                c.execute("INSERT OR REPLACE INTO mapping_overrides VALUES (?,?,?,?)", (wid, code, category, subcategory))
                self._audit(c, wid, "mapping.set", f"{code} -> {category}{'/' + subcategory if subcategory else ''}")

    # ------------------------------------------------------------- custom KPIs
    def list_kpis(self, wid: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM custom_kpis WHERE workspace_id = ? ORDER BY id", (wid,)).fetchall()
        return [{"id": r["id"], "name": r["name"], "formula": r["formula"], "format": r["format"],
                 "polarity": r["polarity"]} for r in rows]

    def add_kpi(self, wid: str, name: str, formula: str, fmt: str = "number", polarity: int = 1) -> dict:
        self.get_workspace(wid)
        with self.tx() as c:
            cur = c.execute("INSERT INTO custom_kpis (workspace_id, name, formula, format, polarity) VALUES (?,?,?,?,?)",
                            (wid, name, formula, fmt, polarity))
            self._audit(c, wid, "kpi.added", f"{name} = {formula}")
            kid = cur.lastrowid
        return {"id": kid, "name": name, "formula": formula, "format": fmt, "polarity": polarity}

    def delete_kpi(self, wid: str, kid: int) -> None:
        with self.tx() as c:
            if not c.execute("DELETE FROM custom_kpis WHERE workspace_id = ? AND id = ?", (wid, kid)).rowcount:
                raise NotFound(kid)
            self._audit(c, wid, "kpi.deleted", str(kid))

    # ------------------------------------------------------------- notes / checklist
    def get_notes(self, wid: str, period: str) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM notes WHERE workspace_id = ? AND period = ?", (wid, period)).fetchall()
        return {r["account_code"]: {"text": r["text"], "author": r["author"], "updated_at": r["updated_at"]} for r in rows}

    def set_note(self, wid: str, period: str, code: str, text: str, author: str | None = None) -> None:
        self.get_workspace(wid)
        text = (text or "").strip()
        with self.tx() as c:
            if not text:
                c.execute("DELETE FROM notes WHERE workspace_id = ? AND period = ? AND account_code = ?", (wid, period, code))
            else:
                c.execute("INSERT OR REPLACE INTO notes VALUES (?,?,?,?,?,?)", (wid, period, code, text, author, _now()))
            self._audit(c, wid, "note.saved", f"{period} {code}")

    def get_checklist(self, wid: str, period: str) -> dict[str, bool]:
        with self._lock:
            rows = self._conn.execute("SELECT task_key, done FROM checklist WHERE workspace_id = ? AND period = ?",
                                      (wid, period)).fetchall()
        return {r["task_key"]: bool(r["done"]) for r in rows}

    def set_checklist(self, wid: str, period: str, key: str, done: bool) -> None:
        self.get_workspace(wid)
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO checklist VALUES (?,?,?,?,?)", (wid, period, key, int(done), _now()))
            self._audit(c, wid, "checklist." + ("done" if done else "reopened"), f"{period} {key}")

    # ------------------------------------------------------------- audit
    def _audit(self, c: sqlite3.Connection, wid: str, action: str, detail: str = "") -> None:
        c.execute("INSERT INTO audit (workspace_id, ts, action, detail) VALUES (?,?,?,?)", (wid, _now(), action, detail))

    def audit_log(self, wid: str, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT ts, action, detail FROM audit WHERE workspace_id = ? ORDER BY id DESC LIMIT ?",
                                      (wid, limit)).fetchall()
        return [dict(r) for r in rows]
