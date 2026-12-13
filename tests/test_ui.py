"""The page in a real browser engine. UI_BROWSER=chromium (default) or webkit (close to Safari)."""
import os

import pytest

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect


@pytest.fixture
def page(app, video):
    app.post("/api/open", {"path": str(video)})
    with playwright.sync_playwright() as p:
        browser = getattr(p, os.environ.get("UI_BROWSER", "chromium")).launch()
        page = browser.new_page()
        page.add_init_script("localStorage.ts_help_seen='1'")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app.url)
        expect(page.locator("#list .row")).to_have_count(3, timeout=60000)
        yield page
        assert not errors
        browser.close()


def test_merge_delete_undo(page):
    rows = page.locator("#list .row")
    rows.nth(0).click()
    page.click("#mergeBtn")
    expect(rows).to_have_count(2)
    page.click("#undoBtn")
    expect(rows).to_have_count(3)
    rows.nth(1).locator(".x").click()
    expect(rows).to_have_count(2)
    page.click("#undoBtn")
    expect(rows).to_have_count(3)


def test_whole_video_mode_keeps_takes(page):
    page.click("#mWhole")
    expect(page.locator("#exportBtn")).to_contain_text("trimmed video")
    page.click("#mTakes")
    expect(page.locator("#list .row")).to_have_count(3)


def test_export_shows_progress_and_finishes(page, app):
    page.locator("#list .row").nth(1).click()
    page.fill("#prefix", "Lesson 1")
    page.click("#exportBtn")
    expect(page.locator("#expTitle")).to_contain_text("finished", timeout=60000)
    assert (app.out / "Lesson 1.mp4").is_file()


def test_volume_auto_and_slider(page):
    page.locator("#list .row").nth(1).click()
    page.click("#gainAuto")
    expect(page.locator("#gainVal")).to_contain_text("-", timeout=30000)
    page.locator("#gain").fill("9")
    expect(page.locator("#gainVal")).to_have_text("+9 dB")


def test_quit_button(page, app):
    page.click("#quitBtn")
    expect(page.locator("body")).to_contain_text("is closed")
    assert app.proc.wait(timeout=20) == 0
