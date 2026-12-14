"""Browser end-to-end walkthrough: demo -> command centre -> each report type -> chat -> memo.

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
from closeloop.sample_data import write_team_report_sample  # noqa: E402

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def base_url(tmp_path_factory):
    db = tmp_path_factory.mktemp("e2e") / "e2e.db"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(str(db)), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=5)


@pytest.fixture
def page(base_url):
    try:
        with pw.sync_playwright() as p:
            exe = os.environ.get("CLOSELOOP_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)
            try:
                browser = p.chromium.launch()
            except pw.Error:
                if not exe:
                    raise
                browser = p.chromium.launch(executable_path=exe, args=["--headless", "--no-sandbox"])
            pg = browser.new_page(viewport={"width": 1440, "height": 950})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base_url)
            yield pg
            browser.close()
            assert not errors, errors
    except pw.Error as exc:  # pragma: no cover - environment without a browser
        pytest.skip(f"Chromium unavailable: {exc}")


def test_full_walkthrough(page, tmp_path):
    page.click("#btn-demo-hero")
    page.wait_for_selector(".port-card >> nth=5")
    assert page.locator(".port-card").count() == 6

    # receivables
    page.click('.port-card:has-text("Receivables")')
    page.wait_for_selector(".kpi-value")
    assert page.locator("#tabs [role=tab]").all_inner_texts()[:3] == ["Overview", "Aging", "Customers 1"]
    page.click('[data-tab="parties"]')
    page.wait_for_selector(".risk.r-high")
    page.fill("textarea[data-code='Quarry Stone Ltd']", "Account on hold; payment plan agreed")
    page.wait_for_selector(".note-meta .saved")

    # payables: duplicate bill
    page.click("#nav-home")
    page.click('.port-card:has-text("Payables")')
    page.click('[data-tab="items"]')
    page.wait_for_selector("text=Possible duplicate bills")
    assert page.locator(".item").count() == 1

    # ledger + bring-your-own report
    page.click("#nav-home")
    page.click('.port-card:has-text("Month-end close")')
    page.wait_for_selector(".kpi-value")
    page.click('[data-tab="myreport"]')
    page.set_input_files("#tpl-file", write_team_report_sample(str(tmp_path)))
    page.wait_for_selector(".recon.ok")
    assert "15/15" in page.inner_text(".recon")

    # ask your data
    page.keyboard.press("Escape")
    page.click("#btn-ask")
    page.fill("#chat-input", "Why did EBITDA change?")
    page.press("#chat-input", "Enter")
    page.wait_for_selector(".msg-chart svg")
    assert "EBITDA" in page.locator(".msg.bot").last.inner_text()
    page.click("#chat-close")

    # memo
    page.click('[data-tab="overview"]')
    page.click("#open-memo")
    page.wait_for_selector(".memo h2")
    assert "month-end report" in page.inner_text(".memo h2")
    page.keyboard.press("Escape")

    # bank reconciliation: planted 270.00 transposition
    page.click("#nav-home")
    page.click('.port-card:has-text("Bank reconciliation")')
    page.wait_for_selector(".t.stmt")
    assert "$270" in page.inner_text(".t.stmt")

    # report builder: aging dashboard from a plain Excel file
    page.click("#nav-home")
    page.click('.port-card:has-text("Report builder")')
    page.wait_for_selector("text=Needs action")
    assert "Quarry Stone" in page.inner_text("main")

    # filter to one sales rep's book and confirm the dashboard narrows
    page.click('.fdim:has-text("Sales Rep")')
    page.click(".fvals .fval >> nth=0")
    page.wait_for_selector(".fb-active")
    assert "reflect this selection" in page.inner_text(".fb-active")
    page.click("#fb-clear")
    page.wait_for_selector(".fb-active", state="detached")

    # collections contest: daily leaderboard + configurable classification rules
    page.click("#nav-home")
    page.click('.port-card:has-text("Collections contest")')
    page.wait_for_selector(".podium")
    assert page.locator(".podium").count() == 3
    assert "collected" in page.inner_text(".headline")
    page.click('[data-tab="wow"]')
    page.wait_for_selector("#wow-chart svg")
    page.click('[data-tab="setup"]')
    page.wait_for_selector(".rule")
    assert page.locator(".rule").count() >= 1
    assert "excluded" in page.inner_text("#coll-preview")
