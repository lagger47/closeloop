"""Close controls: automated data-quality and integrity checks.

Each check returns ``{key, label, status, detail, items}`` where status is one of
``pass`` / ``warn`` / ``fail`` / ``info``. These feed the Close Confidence Score
and the auto-completed checklist items.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .engine import Prepared


def _chk(key, label, status, detail, items=None) -> dict:
    return {"key": key, "label": label, "status": status, "detail": detail, "items": items or []}


def _expected_periods(first: str, last: str) -> list[str]:
    from .engine import shift_period

    out, p = [], first
    while p <= last:
        out.append(p)
        p = shift_period(p, 1)
    return out


def run_checks(prep: Prepared, period: str, prior_p: str | None, report: dict, ingest_warnings: list[str]) -> list[dict]:
    df = prep.df
    cur = df[df["period"] == period]
    mat = report["flux"]["threshold_abs"]
    cur_codes = set(cur["account_code"])
    out: list[dict] = []

    # 1. trial balance balances
    if prep.sign_convention != "tb":
        out.append(_chk("tb_balance", "Trial balance nets to zero", "info",
                        "Amounts use natural signs (revenue and expenses both positive), so the debit = credit test is skipped."))
    elif not prep.has_bs:
        out.append(_chk("tb_balance", "Trial balance nets to zero", "info",
                        "File contains P&L accounts only - upload the full trial balance to test debits = credits."))
    else:
        diff = float(cur["amount"].sum())
        if abs(diff) <= 1.0:
            out.append(_chk("tb_balance", "Trial balance nets to zero", "pass", "Debits equal credits."))
        else:
            out.append(_chk("tb_balance", "Trial balance nets to zero", "fail",
                            f"Out of balance by {diff:,.2f}. Check for a missing account or partial export."))

    # 2. unmapped accounts
    unm = cur[cur["category"] == "unmapped"].groupby(["account_code", "account_name"])["value"].sum()
    if unm.empty:
        out.append(_chk("mapping", "Every account is mapped", "pass", "All accounts have a reporting category."))
    else:
        items = [f"{c} {n} ({v:,.0f})" for (c, n), v in unm.items()]
        material = bool((unm.abs() >= mat).any())
        out.append(_chk("mapping", "Every account is mapped", "fail" if material else "warn",
                        f"{len(unm)} account(s) need a category - they are excluded from the P&L until mapped.",
                        items))

    # 3. new / missing accounts vs prior month
    if prior_p:
        hist_codes = set(df.loc[df["period"] < period, "account_code"])
        new = sorted(cur_codes - hist_codes)
        if new:
            names = cur.drop_duplicates("account_code").set_index("account_code")["account_name"]
            out.append(_chk("new_accounts", "No unexpected new accounts", "warn",
                            f"{len(new)} account(s) appear for the first time - confirm they were set up intentionally.",
                            [f"{c} {names[c]}" for c in new]))
        else:
            out.append(_chk("new_accounts", "No unexpected new accounts", "pass", "Chart of accounts unchanged."))

        pri = df[df["period"] == prior_p].groupby(["account_code", "account_name"])["value"].sum()
        gone = [(c, n, v) for (c, n), v in pri.items() if c not in cur_codes and abs(v) >= mat]
        if gone:
            out.append(_chk("missing_accounts", "No material accounts went missing", "warn",
                            f"{len(gone)} account(s) had material balances last month but nothing this month.",
                            [f"{c} {n} (was {v:,.0f})" for c, n, v in gone]))
        else:
            out.append(_chk("missing_accounts", "No material accounts went missing", "pass",
                            "Every material account from last month is present."))

    # 4. unusual signs on P&L accounts
    pl = cur[cur["statement"] == "PL"].groupby(["account_code", "account_name", "category"])["value"].sum()
    odd = [(c, n, v) for (c, n, _cat), v in pl.items() if v < 0 and abs(v) >= mat]
    if odd:
        out.append(_chk("signs", "P&L accounts carry expected signs", "warn",
                        f"{len(odd)} account(s) have a contra (reversed) balance - often a reversed accrual or misposting.",
                        [f"{c} {n} ({v:,.0f})" for c, n, v in odd]))
    else:
        out.append(_chk("signs", "P&L accounts carry expected signs", "pass", "No material contra balances."))

    # 5. period continuity
    expected = _expected_periods(prep.periods[0], period)
    gaps = [p for p in expected if p not in prep.periods]
    if gaps:
        out.append(_chk("continuity", "No missing months", "warn",
                        f"{len(gaps)} month(s) missing in the history, so month-over-month comparisons may skip a month.",
                        gaps))
    else:
        out.append(_chk("continuity", "No missing months", "pass", f"{len(expected)} consecutive month(s) loaded."))

    # 6. budget coverage
    pl_codes = set(cur.loc[cur["statement"] == "PL", "account_code"])
    if not report["comparatives"]["has_budget"]:
        out.append(_chk("budget", "Budget loaded", "info",
                        "No budget column found. Add a 'Budget' column to unlock budget-vs-actual analysis."))
    else:
        budgeted = set(cur.loc[(cur["statement"] == "PL") & cur["budget_value"].notna(), "account_code"])
        cov = len(budgeted) / len(pl_codes) if pl_codes else 1.0
        out.append(_chk("budget", "Budget covers the P&L", "pass" if cov >= 0.8 else "warn",
                        f"{cov:.0%} of P&L accounts have a budget."))

    # 7. round-sum estimates (auditor heuristic)
    rnd = [(c, n, v) for (c, n, _), v in pl.items() if abs(v) >= max(mat, 5000) and abs(v) % 1000 == 0]
    out.append(_chk("round_amounts", "Manual estimates flagged for support", "info" if rnd else "pass",
                    (f"{len(rnd)} account(s) have perfectly round balances - typical of manual accruals; keep support on file."
                     if rnd else "No suspiciously round balances."),
                    [f"{c} {n} ({v:,.0f})" for c, n, v in rnd]))

    # 8. ingestion notes
    if ingest_warnings:
        out.append(_chk("ingest", "File imported cleanly", "warn", "The import made some adjustments.", list(ingest_warnings)))
    else:
        out.append(_chk("ingest", "File imported cleanly", "pass", "No rows were skipped or merged."))
    return out
