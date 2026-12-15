"""Shared workspace settings and period labelling for CloseLoop AR."""

from __future__ import annotations

from calendar import month_name
from datetime import date

# Auto-import: watch a local folder (e.g. a OneDrive/SharePoint-synced path) and ingest new
# daily AR files automatically. `seen`, `last_scan`, `last_result` are runtime state the watcher
# maintains; the rest is user configuration. No network, no login — the file is already on the
# machine via the sanctioned sync client, so it works offline and respects the laptop's controls.
DEFAULT_AUTO_IMPORT: dict = {
    "enabled": False,
    "path": "",
    "pattern": "*.csv;*.xlsx;*.xls",
    "seen": {},            # {file_signature: period} — what has already been ingested
    "last_scan": None,     # ISO timestamp of the most recent scan
    "last_result": None,   # summary of that scan (imported / errors / counts)
}

# Workspace-level settings the AR views honour.
DEFAULT_SETTINGS: dict = {
    "company_name": "",
    "currency": "USD",
    # Collection-target baseline: each analyst's daily target is `pct` of their portfolio
    # (`basis`: total AR "open" or "past_due"), overridable per analyst by name.
    "baseline": {"basis": "open", "pct": 0.10, "overrides": {}},
    "auto_import": dict(DEFAULT_AUTO_IMPORT),
}


def period_label(p: str) -> str:
    """Human label for a snapshot key: a daily date (YYYY-MM-DD) or a month (YYYY-MM)."""
    parts = p.split("-")
    if len(parts) == 3:  # a daily snapshot date, YYYY-MM-DD
        try:
            return date.fromisoformat(p).strftime("%d %b %Y")
        except ValueError:
            return p
    if len(parts) == 2:
        try:
            return f"{month_name[int(parts[1])]} {parts[0]}"
        except (ValueError, IndexError):
            return p
    return p
