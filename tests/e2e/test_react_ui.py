"""End-to-end checks for the React app served at "/" (the classic page lives at /classic)."""
import os
import socket
import threading
import time
from pathlib import Path

import pytest

uvicorn = pytest.importorskip("uvicorn")
pytest.importorskip("playwright")

from closeloop.api import create_app  # noqa: E402

pytestmark = pytest.mark.e2e
UI_BUILT = (Path(__file__).resolve().parents[2] / "src" / "closeloop" / "web" / "ui" / "index.html").is_file()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    if not UI_BUILT:
        pytest.skip("React app not built (run npm run build in frontend/)")
    port = _free_port()
    app = create_app(str(tmp_path_factory.mktemp("rx") / "rx.db"))
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=5)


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
        pg = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors: list[str] = []
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg._cl_errors = errors
        yield pg
        browser.close()


def _open_demo(page, server):
    page.goto(server + "/#/home", wait_until="networkidle")
    if page.locator("#btn-demo-hero").count():
        page.click("#btn-demo-hero")
    else:
        page.locator(".port-card").first.click()
    page.wait_for_selector(".kpi", timeout=60000)


# distinct grid rows in the Breakdown table (pinned + scrolling parts render one element each)
ROWS = "new Set([...document.querySelectorAll('[data-testid=bd-grid] .ag-row[row-index]')].map(e => e.getAttribute('row-index'))).size"


def _tab(page, key):
    page.click(f'[data-tab="{key}"]')
    page.wait_for_function("() => !document.querySelector('[aria-busy=true]')", timeout=30000)


def test_every_page_renders_without_errors(page, server):
    _open_demo(page, server)
    labels = " ".join(page.locator(".kpi").all_inner_texts())
    for k in ("Total AR", "Past due", "Collected (MTD)", "Promised to pay", "Baseline target"):
        assert k in labels
    assert page.locator('[data-testid="exec-summary"] .ins').count() >= 3
    assert page.locator(".ptp-card").count() == 1
    assert "When it should be collected" in page.locator(".ptp-card").inner_text()
    for key, must in [("cfo", "Promises kept"), ("month", "Day by day"), ("collections", "How the cash came in"), ("disputes", "Resolved this month"),
                      ("analysts", "Leaderboard"), ("breakdown", "Break down by"), ("leaders", "Top 5 customers"),
                      ("customers", "All customers"), ("mapping", "Customer → analyst mapping"),
                      ("setup", "Row classification rules"), ("uploads", "Daily uploads")]:
        _tab(page, key)
        page.wait_for_selector(f"text={must}", timeout=30000)
    assert page._cl_errors == []


def test_chart_click_drills_and_table_card_opens_grid(page, server):
    _open_demo(page, server)
    _tab(page, "collections")
    card = page.locator('[data-testid="table-card"]').first
    card.locator("[data-table]").click()
    page.wait_for_selector('[data-testid="modal-grid"] .ag-row')
    assert page.locator('[data-testid="modal-grid"] .ag-row').count() >= 2
    page.keyboard.press("Escape")
    assert page.locator(".drill-panel").count() == 0
    # click the first bar of a ranking chart → that slice's figures
    _tab(page, "leaders")
    chart = page.locator(".chart-hbars").first
    chart.wait_for()
    box = chart.bounding_box()
    page.mouse.click(box["x"] + 230, box["y"] + 18)
    page.wait_for_selector(".drill-panel .drill-table")
    assert "Total AR" in page.locator(".drill-panel").inner_text()
    page.keyboard.press("Escape")


def test_contest_ranks_and_switches_to_dispute(page, server):
    _open_demo(page, server)
    _tab(page, "analysts")
    page.wait_for_selector('[data-testid="leaderboard"] .ag-row')
    assert "% of portfolio collected from past due" in page.locator(".rank-note").inner_text()
    page.click('[data-adim="dispute_analyst"]')
    page.wait_for_selector("text=% of deductions resolved this month")
    assert page.locator("#bl-pct").count() == 0           # no cash baseline for dispute analysts
    page.locator(".podium").first.click()
    page.wait_for_selector("#an-back")
    assert page.locator(".kpi").count() >= 4
    page.click("#an-back")
    page.wait_for_selector('[data-testid="leaderboard"]')


def test_day_step_filters_breakdown_and_theme(page, server):
    _open_demo(page, server)
    last = page.locator("#period-select").input_value()
    page.click('[aria-label="Previous day"]')
    page.wait_for_function(f"() => document.querySelector('#period-select').value !== '{last}'")
    _tab(page, "breakdown")
    page.select_option("#bd-dim", "region")
    page.wait_for_function(f"() => {ROWS} >= 2", timeout=30000)
    page.click('#filterbar [data-dim="region"]')
    page.locator('#filterbar input[type=checkbox]').first.check()
    page.wait_for_selector("#filterbar .chip.sel")
    page.wait_for_function(f"() => {ROWS} === 1", timeout=30000)
    page.click("#fb-clear")
    page.click("#btn-theme")
    assert page.evaluate("document.documentElement.getAttribute('data-theme')") == "dark"
    page.click("#btn-theme")
    assert page._cl_errors == []


CFO_ROWS = "new Set([...document.querySelectorAll('[data-testid=cfo-customers] .ag-row[row-index]')].map(e => e.getAttribute('row-index'))).size"


def test_cfo_view_plant_by_customer_switches_group_and_drills(page, server):
    _open_demo(page, server)
    _tab(page, "cfo")
    page.wait_for_selector('[data-testid="cfo-page"]')
    kpis = " ".join(page.locator(".kpi").all_inner_texts())
    for k in ("Disputes open", "Promised to pay", "Promises kept", "Collected on a promise"):
        assert k in kpis
    assert page.locator("#cfo-group").input_value() == "plant"
    page.wait_for_function(f"() => {CFO_ROWS} >= 1", timeout=30000)
    head = page.locator('[data-testid="cfo-customers"] h3').inner_text()
    # click the second plant's bar → its customers replace the first plant's
    chart = page.locator(".chart-hbars").first
    chart.scroll_into_view_if_needed()
    box = chart.bounding_box()
    page.mouse.click(box["x"] + 230, box["y"] + 18 + 31)
    page.wait_for_function(f"() => document.querySelector('[data-testid=cfo-customers] h3').innerText !== {head!r}")
    for t in ("cfo-disputes", "cfo-ptp", "cfo-all-customers"):
        assert page.locator(f'[data-testid="{t}"] .ag-row').count() >= 1
    # a customer row opens that customer's figures
    page.locator('[data-testid="cfo-all-customers"] .ag-row[row-index="0"] [col-id="open"]').first.click()
    page.wait_for_selector(".drill-panel .drill-table")
    page.keyboard.press("Escape")
    page.select_option("#cfo-group", "region")
    page.wait_for_selector("text=Total AR by region")
    assert page._cl_errors == []


def test_table_exports_save_to_the_chosen_folder_and_top_n_picker(page, server, tmp_path):
    import requests

    _open_demo(page, server)
    # "Where to save…" → always save into one folder
    page.click("#btn-export")
    page.click("#exp-where")
    page.wait_for_selector("#modal-where[open]")
    page.locator('#modal-where input[name="where"]').nth(1).check()
    page.fill("#where-folder", str(tmp_path))
    page.click("#where-save")
    page.wait_for_selector("text=Exports will be saved to")
    # a chart card's table → CSV and Excel land in that folder
    _tab(page, "collections")
    page.locator('[data-testid="table-card"]').first.locator("[data-table]").click()
    page.wait_for_selector('[data-testid="modal-grid"] .ag-row')
    page.click("[data-table-csv]")
    page.wait_for_selector("text=Saved ")
    page.click("[data-table-xlsx]")
    page.wait_for_function("() => document.querySelectorAll('.toast').length >= 2 || true")
    for _ in range(100):
        if len(list(tmp_path.glob("*.xlsx"))) >= 1 and len(list(tmp_path.glob("*.csv"))) >= 1:
            break
        time.sleep(0.1)
    csvs, xlsxs = list(tmp_path.glob("*.csv")), list(tmp_path.glob("*.xlsx"))
    assert csvs and xlsxs
    assert csvs[0].read_text(encoding="utf-8-sig").count("\n") >= 2
    page.keyboard.press("Escape")
    # the whole report goes to the same folder
    page.click("#btn-export")
    page.click("#exp-xlsx")
    for _ in range(150):
        if len(list(tmp_path.glob("*leadership*.xlsx"))):
            break
        time.sleep(0.1)
    assert list(tmp_path.glob("*leadership*.xlsx"))
    # every on-page table has its own Export buttons: the Summary's top past-due table → CSV
    _tab(page, "cfo")
    page.wait_for_selector('[data-testid="cfo-top-pastdue"] [data-grid-csv]')
    page.locator('[data-testid="cfo-top-pastdue"] [data-grid-csv]').click()
    for _ in range(100):
        if list(tmp_path.glob("Top * customers by past due*.csv")):
            break
        time.sleep(0.1)
    got = list(tmp_path.glob("Top * customers by past due*.csv"))
    assert got and got[0].read_text(encoding="utf-8-sig").splitlines()[0].startswith("Customer,Past due")
    requests.put(server + "/api/export-settings", json={"mode": "ask"}, timeout=10)

    # Show top N: the summary's top-past-due table follows the picker
    _tab(page, "cfo")
    page.wait_for_selector('[data-testid="cfo-top-pastdue"]')
    grid_rows = ("new Set([...document.querySelectorAll('[data-testid=cfo-top-pastdue-grid] .ag-row[row-index]')]"
                 ".map(e => e.getAttribute('row-index'))).size")
    page.select_option("#top-n", "5")
    page.wait_for_function(f"() => {grid_rows} === 5", timeout=15000)
    assert "Top 5 customers by past due" in page.locator('[data-testid="cfo-top-pastdue"] h3').inner_text()
    page.select_option("#top-n", "other")
    page.fill("#top-n", "7")
    page.keyboard.press("Enter")
    page.wait_for_function(f"() => {grid_rows} === 7", timeout=15000)
    assert page.locator('[data-testid="cfo-top-disputes"] .chart-stacked').count() == 1
    page.select_option("#top-n", "10")
    assert page._cl_errors == []


def test_summary_breakdown_switch_shows_choice_at_once_and_refreshes(page, server):
    _open_demo(page, server)
    _tab(page, "cfo")
    page.wait_for_selector('[data-testid="cfo-page"][aria-busy="false"]')
    for g, word in (("region", "regions"), ("country", "countries"), ("plant", "plants")):
        page.select_option("#cfo-group", g)
        assert page.locator("#cfo-group").input_value() == g        # no snapping back while it loads
        page.wait_for_selector(f"text=Top 10 {word} by open disputes, by reason", timeout=30000)
        page.wait_for_selector('[data-testid="cfo-page"][aria-busy="false"]')
    # the choice is remembered when you come back to the tab
    page.select_option("#cfo-group", "region")
    page.wait_for_selector("text=Top 10 regions by open disputes, by reason")
    _tab(page, "overview")
    _tab(page, "cfo")
    page.wait_for_selector("text=Top 10 regions by open disputes, by reason")
    assert page.locator("#cfo-group").input_value() == "region"
    page.select_option("#cfo-group", "plant")
    assert page._cl_errors == []
