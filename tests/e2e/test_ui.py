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
    page.goto(server, wait_until="networkidle")
    page.click("#btn-demo")
    page.wait_for_selector(".kpi-value", timeout=20000)

    # Overview KPIs + insight strip present
    kpis = page.locator(".kpi-label").all_inner_texts()
    assert "Total AR" in kpis and "Past due" in kpis and "Baseline target" in kpis
    assert "Promised to pay" in kpis                  # PTP KPI tile
    assert page.locator(".insights .ins").count() >= 1
    assert page.locator(".hchart svg").count() >= 3  # trend lines + stacked daily + splits

    # Promise-to-pay card (demo carries a status column with "Set to pay"/"PTP" notes)
    assert page.locator(".ptp-card").count() == 1
    assert page.locator(".ptp-card tbody tr").count() >= 1
    assert page.locator(".ptp-card .ptp-tag").count() >= 1   # the status note shown as a tag

    # Click-to-drill: a chart mark opens the figures behind it, with a focus-the-slice action
    page.locator(".hb.ck[data-drill]").first.click()
    page.wait_for_selector("#drill:not([hidden]) .drill-panel")
    assert page.locator(".drill-table tr").count() >= 3
    page.keyboard.press("Escape")
    page.wait_for_selector("#drill:not([hidden])", state="detached")

    # Breakdown: switch dimension to region
    page.click('#tabs button[data-tab="breakdown"]')
    page.wait_for_selector("#dim-pick")
    page.check('#dim-pick input[value="region"]', force=True)
    page.wait_for_selector(".data-table")
    assert page.locator(".data-table tbody tr").count() >= 2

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

    # Explore: a chart for every dimension + day-over-day comparison
    page.click('#tabs button[data-tab="explore"]')
    page.wait_for_selector(".ex-grid .ex-card")
    assert page.locator(".ex-grid .ex-card").count() >= 5          # one card per varying dimension
    assert page.locator(".ex-card .hchart svg").count() >= 5
    page.locator('.ex-measures [data-m="collected"]').click(force=True)   # switch measure (client-side)
    page.wait_for_selector(".ex-card .hchart svg")
    page.select_option("#ex-cmp", index=1)                         # pick a compare day → day-over-day
    page.wait_for_selector("#ex-diff", timeout=15000)
    page.locator("#ex-diff").click(force=True)                     # show the movement (diverging) view
    page.wait_for_selector(".ex-card .hchart svg")

    # Customers drill-down
    page.click('#tabs button[data-tab="customers"]')
    page.wait_for_selector(".data-table.amap", state="detached")
    page.wait_for_selector(".data-table tbody tr")

    # Analysts contest: leaderboard, baseline controls, drill-down
    page.click('#tabs button[data-tab="analysts"]')
    page.wait_for_selector(".podium")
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
    # late render under the newly-selected tab (explore's fetch resolving after analysts rendered).
    page.click('#tabs button[data-tab="explore"]')
    page.click('#tabs button[data-tab="analysts"]')   # switch before explore finishes loading
    page.wait_for_selector(".podium")                 # analysts content wins
    page.wait_for_timeout(1500)                       # let the stale explore fetch resolve
    assert page.locator("#panel .ex-toolbar").count() == 0, "stale Explore render clobbered Analysts"
    assert page.locator('#tabs button[data-tab="analysts"][aria-selected="true"]').count() == 1

    # Home / portfolio
    page.click("#brand-home")
    page.wait_for_selector(".port-card")

    assert page._cl_errors == [], f"console errors: {page._cl_errors}"
