"""SQLite persistence for CloseLoop AR. One file, zero setup, safe to back up.

A *workspace* holds one AR portfolio: its daily global-AR-report snapshots (the raw uploaded files, kept so
the views can be recomputed any time), the column mapping + classification rules learned from the first
upload, the customer -> analyst mapping, workspace settings and an audit trail.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from .engine import DEFAULT_AUTO_IMPORT, DEFAULT_SETTINGS

KINDS = ("ar",)

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL, kind TEXT,
    settings TEXT NOT NULL DEFAULT '{}', column_map TEXT
);
CREATE TABLE IF NOT EXISTS datasets (
    workspace_id TEXT NOT NULL, period TEXT NOT NULL, filename TEXT NOT NULL, content BLOB NOT NULL,
    info TEXT, uploaded_at TEXT NOT NULL, PRIMARY KEY (workspace_id, period),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS analyst_map (
    workspace_id TEXT PRIMARY KEY, data TEXT NOT NULL, filename TEXT, rows INTEGER, updated_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL, period TEXT NOT NULL,
    filename TEXT, uploaded_at TEXT NOT NULL, row_count INTEGER, warnings TEXT,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL, ts TEXT NOT NULL,
    action TEXT NOT NULL, detail TEXT,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT);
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
    def create_workspace(self, name: str, settings: dict | None = None, kind: str = "ar") -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("Workspace name is required.")
        if kind not in KINDS:
            raise ValueError("Workspace type must be one of: " + ", ".join(KINDS) + ".")
        wid = uuid.uuid4().hex[:12]
        st = {**DEFAULT_SETTINGS, "company_name": name, **(settings or {})}
        with self.tx() as c:
            c.execute("INSERT INTO workspaces (id, name, created_at, kind, settings) VALUES (?,?,?,?,?)",
                      (wid, name, _now(), kind, json.dumps(st)))
            self._audit(c, wid, "workspace.created", name)
        return self.get_workspace(wid)

    def list_workspaces(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT w.*, (SELECT COUNT(*) FROM datasets d WHERE d.workspace_id = w.id) AS n_periods,
                          (SELECT MAX(period) FROM datasets d WHERE d.workspace_id = w.id) AS latest_period
                   FROM workspaces w ORDER BY created_at DESC""").fetchall()
        return [self._ws(r) for r in rows]

    def get_workspace(self, wid: str) -> dict:
        with self._lock:
            r = self._conn.execute(
                """SELECT w.*, (SELECT COUNT(*) FROM datasets d WHERE d.workspace_id = w.id) AS n_periods,
                          (SELECT MAX(period) FROM datasets d WHERE d.workspace_id = w.id) AS latest_period
                   FROM workspaces w WHERE id = ?""", (wid,)).fetchone()
        if not r:
            raise NotFound(wid)
        return self._ws(r)

    @staticmethod
    def _ws(r: sqlite3.Row) -> dict:
        return {"id": r["id"], "name": r["name"], "created_at": r["created_at"], "kind": r["kind"] or "ar",
                "settings": {**DEFAULT_SETTINGS, **json.loads(r["settings"] or "{}")},
                "column_map": json.loads(r["column_map"]) if r["column_map"] else None,
                "n_periods": r["n_periods"], "latest_period": r["latest_period"]}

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

    # ------------------------------------------------------------- column mapping + rules
    def set_column_map(self, wid: str, column_map: dict) -> None:
        self.get_workspace(wid)
        with self.tx() as c:
            c.execute("UPDATE workspaces SET column_map = ? WHERE id = ?", (json.dumps(column_map), wid))
            self._audit(c, wid, "mapping.saved", "")

    # ------------------------------------------------------------- daily snapshots
    def save_snapshot(self, wid: str, period: str, filename: str, content: bytes, info: dict, rows: int,
                      warnings: list[str]) -> None:
        """Store one day's raw global-AR-report file (re-uploading a date replaces it)."""
        self.get_workspace(wid)
        with self.tx() as c:
            replaced = c.execute("DELETE FROM datasets WHERE workspace_id = ? AND period = ?", (wid, period)).rowcount
            c.execute("INSERT INTO datasets VALUES (?,?,?,?,?,?)",
                      (wid, period, filename, content, json.dumps(info, default=str), _now()))
            c.execute("INSERT INTO uploads (workspace_id, period, filename, uploaded_at, row_count, warnings) "
                      "VALUES (?,?,?,?,?,?)", (wid, period, filename, _now(), rows, json.dumps(warnings)))
            self._audit(c, wid, "snapshot.replaced" if replaced else "snapshot.loaded",
                        f"{period} from {filename} ({rows} rows)")

    def get_snapshot(self, wid: str, period: str) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM datasets WHERE workspace_id = ? AND period = ?",
                                   (wid, period)).fetchone()
        if not r:
            return None
        return {"period": r["period"], "filename": r["filename"], "content": bytes(r["content"]),
                "info": json.loads(r["info"] or "{}"), "uploaded_at": r["uploaded_at"]}

    def get_all_snapshots(self, wid: str) -> list[dict]:
        """Every stored snapshot for a workspace, oldest date first."""
        self.get_workspace(wid)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM datasets WHERE workspace_id = ? ORDER BY period", (wid,)).fetchall()
        return [{"period": r["period"], "filename": r["filename"], "content": bytes(r["content"]),
                 "info": json.loads(r["info"] or "{}"), "uploaded_at": r["uploaded_at"]} for r in rows]

    def list_snapshot_meta(self, wid: str) -> list[dict]:
        """Every stored day's metadata WITHOUT the file bytes — cheap enough to call on every click
        to check the parse cache; the bytes are fetched with get_snapshot only on a cache miss."""
        self.get_workspace(wid)
        with self._lock:
            rows = self._conn.execute(
                "SELECT period, filename, info, uploaded_at FROM datasets WHERE workspace_id = ? ORDER BY period",
                (wid,)).fetchall()
        return [{"period": r["period"], "filename": r["filename"], "info": json.loads(r["info"] or "{}"),
                 "uploaded_at": r["uploaded_at"]} for r in rows]

    def list_periods(self, wid: str) -> list[dict]:
        self.get_workspace(wid)
        with self._lock:
            rows = self._conn.execute(
                """SELECT u.period, u.filename, u.uploaded_at, u.row_count, u.warnings FROM uploads u
                   JOIN (SELECT period, MAX(id) AS mid FROM uploads WHERE workspace_id = ? GROUP BY period) x
                     ON u.id = x.mid
                   WHERE u.period IN (SELECT period FROM datasets WHERE workspace_id = ?)
                   ORDER BY u.period""", (wid, wid)).fetchall()
        return [{"period": r["period"], "filename": r["filename"], "uploaded_at": r["uploaded_at"],
                 "row_count": r["row_count"], "warnings": json.loads(r["warnings"] or "[]")} for r in rows]

    def delete_period(self, wid: str, period: str) -> None:
        with self.tx() as c:
            if not c.execute("DELETE FROM datasets WHERE workspace_id = ? AND period = ?", (wid, period)).rowcount:
                raise NotFound(period)
            self._audit(c, wid, "snapshot.deleted", period)

    # ------------------------------------------------------------- auto-import config
    def get_auto_import(self, wid: str) -> dict:
        ws = self.get_workspace(wid)
        return {**DEFAULT_AUTO_IMPORT, **(ws["settings"].get("auto_import") or {})}

    def update_auto_import(self, wid: str, changes: dict) -> dict:
        """Deep-merge changes into the workspace's auto_import block (so a config edit from the UI
        never wipes the watcher's runtime `seen`/`last_scan` state, and vice versa)."""
        with self.tx() as c:
            ws = self.get_workspace(wid)
            ai = {**DEFAULT_AUTO_IMPORT, **(ws["settings"].get("auto_import") or {}), **changes}
            settings = {**ws["settings"], "auto_import": ai}
            c.execute("UPDATE workspaces SET settings = ? WHERE id = ?", (json.dumps(settings), wid))
            if {"enabled", "path", "pattern"} & set(changes):
                self._audit(c, wid, "auto_import.configured",
                            f"enabled={ai['enabled']} path={ai['path']!r} pattern={ai['pattern']!r}")
        return ai

    # ------------------------------------------------------------- analyst mapping
    def save_analyst_map(self, wid: str, data: dict, filename: str | None = None) -> None:
        self.get_workspace(wid)
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO analyst_map VALUES (?,?,?,?,?)",
                      (wid, json.dumps(data), filename, len(data), _now()))
            self._audit(c, wid, "analyst_map.saved", f"{len(data)} customers from {filename or 'editor'}")

    def get_analyst_map(self, wid: str) -> dict:
        with self._lock:
            r = self._conn.execute("SELECT data, filename, rows, updated_at FROM analyst_map WHERE workspace_id = ?",
                                   (wid,)).fetchone()
        if not r:
            return {}
        return {"data": json.loads(r["data"]), "filename": r["filename"], "rows": r["rows"],
                "updated_at": r["updated_at"]}

    # ------------------------------------------------------------- app-wide key/value
    def set_meta(self, key: str, value: str) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO app_meta (key, value) VALUES (?, ?)", (key, value))

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            r = self._conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else default

    def pick_start_workspace(self) -> str | None:
        """Which portfolio the app should open on at launch.

        Prefers the last one the user looked at (recorded by the UI), as long as it still exists;
        otherwise, if exactly one portfolio has uploaded data, opens that; otherwise None (home grid).
        """
        wss = self.list_workspaces()
        if not wss:
            return None
        by_id = {w["id"]: w for w in wss}
        last = self.get_meta("last_workspace")
        if last and last in by_id:
            return last
        with_data = [w for w in wss if (w.get("n_periods") or 0) > 0]
        if len(with_data) == 1:
            return with_data[0]["id"]
        if len(wss) == 1:
            return wss[0]["id"]
        return None

    # ------------------------------------------------------------- audit
    def _audit(self, c: sqlite3.Connection, wid: str, action: str, detail: str = "") -> None:
        c.execute("INSERT INTO audit (workspace_id, ts, action, detail) VALUES (?,?,?,?)", (wid, _now(), action, detail))

    def audit_log(self, wid: str, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT ts, action, detail FROM audit WHERE workspace_id = ? ORDER BY id DESC LIMIT ?",
                                      (wid, limit)).fetchall()
        return [dict(r) for r in rows]
