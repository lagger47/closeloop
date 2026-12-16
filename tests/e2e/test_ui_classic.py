"""Browser end-to-end walkthrough of the CloseLoop AR dashboard.

Run with:  pytest -m e2e
Skipped automatically when Playwright or Chromium is not available.
"""
import os
import socket
import threading
import time

import pytest

pw = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from closeloop.api import create_app  # noqa: E402

pytestmark = pytest.mark.e2e


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    port = _free_port()
    db = tmp_path_factory.mktemp("e2e") / "e2e.db"
    app = create_app(str(db))
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def page(server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        exe = os.environ.get("CHROMIUM_PATH", "/opt/pw-browsers/chromium")
        try:
            browser = p.chromium.launch()
        except Exception:
            if not os.path.exists(exe):
                pytest.skip("Chromium not available")
            browser = p.chromium.launch(executable_path=exe, args=["--headless", "--no-sandbox"])
        pg = browser.new_page(viewport={"width": 1380, "height": 1000})
        errors = []
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg._cl_errors = errors
        yield pg
        browser.close()


def test_full_walkthrough(page, server):
    page.goto(server + "/classic", wait_until="networkidle")
    page.click("#btn-demo")
    page.wait_for_selector(".kpi-value", timeout=20000)

    # Overview KPIs + insight strip present
    kpis = page.locator(".kpi-label").all_inner_texts()
    assert "Total AR" in kpis and "Past due" in kpis and "Baseline target" in kpis
    assert "Promised to pay" in kpis                  # PTP KPI tile
    assert page.locator(".insights .ins").count() >= 1
    assert page.locator(".hchart svg").count() >= 3  # trend lines + stacked daily + splits

    # Promise-to-pay card (demo carries a status column with "Set to pay"/"PTP" notes): the dashboard
    # shows only the charts; clicking the card opens every line item in a full table
    assert page.locator(".ptp-card").count() == 1
    assert page.locator(".ptp-card .hchart svg").count() >= 1
    assert page.locator(".ptp-card .ptp-tag").count() == 0      # item list is not on the dashboard itself
    assert page.locator(".ptp-card th", has_text="When it should be collected").count() == 1
    page.locator(".ptp-card [data-table]").click()
    page.wait_for_selector("#drill:not([hidden]) .drill-panel.wide")
    assert page.locator(".drill-panel.wide tbody tr").count() >= 1
    assert page.locator(".drill-panel.wide .ptp-tag").count() >= 1   # the status note shown as a tag
    assert page.locator(".drill-panel.wide [data-table-xlsx]").count() == 1
    page.keyboard.press("Escape")
    page.wait_for_selector("#drill:not([hidden])", state="detached")

    # Click-to-drill: a chart mark opens the figures behind it, with a focus-the-slice action
    page.locator(".hb.ck[data-drill]").first.click()
    page.wait_for_selector("#drill:not([hidden]) .drill-panel")
    assert page.locator(".drill-table tr").count() >= 3
    page.keyboard.press("Escape")
    page.wait_for_selector("#drill:not([hidden])", state="detached")

    # Leaders: region / country / analyst / plant tables, each with the day, vs-last-day, vs-month-start
    # and month-to-date figures, plus the top-5 customers
    page.click('#tabs button[data-tab="leaders"]')
    page.wait_for_selector("#ld-export")
    assert page.locator("#panel .sect-label", has_text="Top 5 customers").count() == 1
    assert page.locator("#panel .card table tbody tr").count() >= 2
    assert page.locator("#panel th", has_text="Collected (MTD)").count() >= 1
    assert page.locator("#panel th", has_text="vs month start").count() >= 1
    # every section is charts only; its full table opens on click
    assert page.locator("#panel .table-card").count() >= 3
    page.locator("#panel .table-card [data-table]").first.click()
    page.wait_for_selector("#drill:not([hidden]) .drill-panel.wide")
    assert page.locator(".drill-panel.wide th", has_text="vs month start").count() >= 1
    assert page.locator(".drill-panel.wide th", has_text="vs last day").count() >= 1
    page.keyboard.press("Escape")
    page.wait_for_selector("#drill:not([hidden])", state="detached")

    # Collections (leader view): where the month's cash came from, plus promise to pay by bucket
    page.click('#tabs button[data-tab="collections"]')
    page.wait_for_selector("#co-export")
    kl = page.locator(".kpi-label").all_inner_texts()
    assert "Collected this month" in kl and "Promised to pay" in kl
    assert page.locator("#panel .table-card").count() >= 4
    assert page.locator("#panel th", has_text="When it should be collected").count() == 1
    assert page.locator("#panel .when").count() >= 2

    # Disputes (leader view): deductions only
    page.click('#tabs button[data-tab="disputes"]')
    page.wait_for_selector("#di-export")
    kl = page.locator(".kpi-label").all_inner_texts()
    assert "Resolved this month" in kl and "Still open" in kl
    assert not any("Collected" in x for x in kl)
    page.locator("#panel .table-card [data-table]").first.click()
    page.wait_for_selector("#drill:not([hidden]) .drill-panel.wide")
    assert page.locator(".drill-panel.wide tbody tr").count() >= 1
    page.keyboard.press("Escape")
    page.wait_for_selector("#drill:not([hidden])", state="detached")

    # Breakdown: any dimension, changes vs last day / month start / a chosen earlier day
    page.click('#tabs button[data-tab="breakdown"]')
    page.wait_for_selector("#bd-dim")
    assert page.locator("#panel th", has_text="vs last day").count() >= 1
    assert page.locator("#panel th", has_text="vs month start").count() >= 1
    cmp_opts = page.locator("#bd-cmp option").all()
    assert len(cmp_opts) >= 3                                  # "none" + at least two earlier days
    pick = cmp_opts[-1].get_attribute("value")
    page.select_option("#bd-cmp", pick)
    page.wait_for_function("document.querySelectorAll('#panel th').length && "
                           "[...document.querySelectorAll('#panel th')].some(t => t.textContent.startsWith('vs ') "
                           "&& !['vs last day','vs month start'].includes(t.textContent))")
    page.select_option("#bd-dim", "region")
    page.wait_for_function("document.querySelector('#bd-dim') && document.querySelector('#bd-dim').value === 'region'")
    assert page.locator("#panel .data-table tbody tr").count() >= 2

    # Filter to one region narrows the book
    page.click('#tabs button[data-tab="overview"]')
    page.wait_for_selector(".filterbar .fdim-btn")
    page.locator(".filterbar .fdim-btn").first.click()
    # all dimension popovers are in the DOM at once (hidden); scope to the open one.
    # Wait on 'attached' not 'visible' — the box resolves instantly but the visibility
    # check flakes under load; force-check bypasses actionability on the open popover.
    page.wait_for_selector(".fdim-pop:not([hidden]) input", state="attached")
    page.locator(".fdim-pop:not([hidden]) input").first.check(force=True)
    page.wait_for_selector("#filterbar .chip.sel")
    page.click("#fb-clear")
    page.wait_for_selector("#filterbar .chip.sel", state="detached")

    # Month trend: every uploaded day of the month, changes vs last day and vs month start
    page.click('#tabs button[data-tab="month"]')
    page.wait_for_selector("#mo-export")
    assert page.locator("#panel .hchart svg").count() >= 2
    assert page.locator("#panel .card table tbody tr").count() >= 2
    assert page.locator("#panel th", has_text="vs month start").count() >= 1

    # Customers drill-down
    page.click('#tabs button[data-tab="customers"]')
    page.wait_for_selector(".data-table.amap", state="detached")
    page.wait_for_selector(".data-table tbody tr")

    # Analysts contest: credit analysts ranked by month-to-date past due collected ÷ opening portfolio
    page.click('#tabs button[data-tab="analysts"]')
    page.wait_for_selector(".podium")
    page.wait_for_selector(".baseline-row")
    assert "% of portfolio collected from past due" in page.locator(".rank-note").inner_text()
    rates = page.locator(".data-table.rowlink tbody tr td:nth-child(3)").all_inner_texts()
    nums = [float(t.strip().split("%")[0]) for t in rates if "%" in t]
    assert nums == sorted(nums, reverse=True), rates           # ranked by the rate, highest first
    # dispute analysts: judged on deductions only, ranked by % of deductions resolved
    page.click('[data-adim="dispute_analyst"]')
    page.wait_for_function("document.querySelector('.rank-note') && "
                           "document.querySelector('.rank-note').textContent.includes('deductions resolved')")
    assert page.locator(".baseline-row").count() == 0
    assert page.locator(".data-table.rowlink th", has_text="Collected").count() == 0
    assert page.locator(".data-table.rowlink th", has_text="% of deductions resolved").count() == 1
    page.click('[data-adim="credit_analyst"]')
    page.wait_for_selector(".baseline-row")
    page.wait_for_selector(".data-table.rowlink tbody tr")
    page.click(".data-table.rowlink tbody tr")
    page.wait_for_selector(".ring")             # per-analyst attainment ring
    page.wait_for_selector("#an-back")
    assert page.locator(".hchart svg").count() >= 3  # daily buckets + two trend lines
    page.click("#an-back")
    page.wait_for_selector(".podium")

    # Analyst mapping editable table (its own tab)
    page.click('#tabs button[data-tab="mapping"]')
    page.wait_for_selector(".data-table.amap tbody tr")

    # Columns & rules preview
    page.click('#tabs button[data-tab="setup"]')
    page.wait_for_selector("#rules .rule")
    page.wait_for_selector("#setup-preview .chip")

    # Daily uploads history
    page.click('#tabs button[data-tab="uploads"]')
    page.wait_for_selector(".data-table tbody tr")

    # Regression: a fast switch between two async panels must not leave the slower one's
    # late render under the newly-selected tab (the month page's fetch resolving after analysts rendered).
    page.click('#tabs button[data-tab="month"]')
    page.click('#tabs button[data-tab="analysts"]')   # switch before the month page finishes loading
    page.wait_for_selector(".podium")                 # analysts content wins
    page.wait_for_timeout(1500)                       # let the stale month fetch resolve
    assert page.locator("#mo-export").count() == 0, "stale Month render clobbered Analysts"
    assert page.locator('#tabs button[data-tab="analysts"][aria-selected="true"]').count() == 1

    # Home / portfolio
    page.click("#brand-home")
    page.wait_for_selector(".port-card")

    assert page._cl_errors == [], f"console errors: {page._cl_errors}"
