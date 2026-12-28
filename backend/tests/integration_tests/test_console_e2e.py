"""Drive the local console and API together with only the model provider replaced."""

import os
import socket
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import pytest
import uvicorn
import yaml
from openai.resources import AsyncModels
from pydantic import SecretStr
from starlette.staticfiles import StaticFiles
from test_calibration import Workspace

from src.app_config import app_config
from src.main import app


@contextmanager
def serve(application, page, port):
    """Keep the console origins while routing Chromium to isolated test servers."""
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{port}"
        target = f"http://127.0.0.1:{listener.getsockname()[1]}"
        page.route(origin + "/**", lambda route: route.continue_(url=route.request.url.replace(origin, target, 1)))
        server = uvicorn.Server(uvicorn.Config(application, log_level="warning", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    pytest.fail(f"Could not start test server on port {port}")
                time.sleep(0.01)
            yield
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def select_sample(page, count):
    page.locator('input[name="sample_size"]').fill(str(count))
    page.get_by_role("button", name="Preview sample").click()
    page.get_by_role("button", name="Confirm selection").click()
    page.get_by_text("Confirmed selection", exact=True).wait_for()


def run_batch(page, mode):
    run_id = f"e2e_{mode.replace(' ', '-')}"
    page.locator('input[name="run_id"]').fill(run_id)
    page.locator('input[name="processing_size"]').fill("2")
    page.locator('input[name="auto_repair"]').check()
    page.get_by_role("button", name=f"Start {mode}").click()
    page.get_by_text("Completed", exact=True).wait_for()
    page.get_by_role("heading", name=run_id, exact=True).wait_for()
    page.get_by_text("Validated 4 / 4").wait_for()
    assert page.locator(".run-entry").count() == 4
    page.locator(".run-entry").last.click()
    assert page.locator(".run-entry").last.get_attribute("aria-pressed") == "true"
    page.get_by_text("Vietnamese", exact=True).wait_for()
    page.reload()
    page.get_by_text("Completed", exact=True).first.wait_for()


def grade_calibration(page):
    page.locator("#cal-id").fill("pilot")
    page.get_by_role("button", name="Open run").click()
    for step in ("Refine", "Grid", "Final"):
        button = page.get_by_role("button", name=f"Run {step}", exact=True)
        button.click()
        page.get_by_text("Blind grading", exact=True).wait_for()
        if step == "Refine":
            page.locator("textarea").fill("Check again")
            page.reload()
            page.locator("textarea").wait_for()
            assert page.locator("textarea").input_value() == "Check again"
        while True:
            flawed = "sai" in page.locator(".cal-pair section").last.inner_text()
            page.get_by_role("button", name="Yes" if flawed else "No", exact=True).click()
            advance = page.get_by_role("button", name="Next", exact=True)
            if advance.is_disabled():
                break
            advance.click()
        page.get_by_role("button", name="Save grades").click()
        button.click()
    page.get_by_text("Locked", exact=True).wait_for()
    page.get_by_text("Calibration report", exact=True).click()


def test_console_with_local_api(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    workspace = Workspace(tmp_path)
    config = workspace.config.model_dump(mode="json", exclude_none=True)
    config["app"]["data_dir"] = str(tmp_path)
    config["translation"]["source"] = "unselected.parquet"
    config["models"] = {"translation": {"model": "openai:alpha"}, "a": {"model": "openai:beta"}}
    path = tmp_path / "pilot.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))

    def build_fakes(providers, roles, clients):
        models = workspace.world.build_models(workspace.config)
        return {name: models[role.model.split(":")[1]] for name, role in roles.items()}

    async def retrieve(self, model):
        return None

    monkeypatch.setattr("src.main.build_models", build_fakes)
    monkeypatch.setattr(AsyncModels, "retrieve", retrieve)
    frontend = Path(__file__).resolve().parents[3] / "frontend"
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        page = browser.new_page()
        page.set_default_timeout(15000)
        page.route("https://**/*", lambda route: route.abort())
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            with serve(StaticFiles(directory=frontend, html=True), page, 5173), serve(app, page, 8000):
                page.goto("http://127.0.0.1:5173/#/sources")
                page.locator('input[type="file"]:enabled').set_input_files(tmp_path / "curated.parquet")
                page.locator(".p-side").get_by_text("Samples by split").wait_for()
                page.locator('.sq[aria-pressed="true"]').click()
                page.locator(".viewer article").first.wait_for()
                page.get_by_role("button", name="Next page").click()
                page.locator(".viewer").get_by_text("Page 2 of").wait_for()
                page.locator(".viewer article b").get_by_text("11", exact=True).wait_for()
                page.keyboard.press("Escape")
                page.locator(".viewer").wait_for(state="hidden")
                select_sample(page, 4)
                page.get_by_role("button", name="Trial run", exact=True).click()
                run_batch(page, "trial run")
                page.get_by_role("link", name="Run history").click()
                page.get_by_text("Samples by source", exact=True).wait_for()
                page.locator(".statistics button.key", has_text="curated").click()
                page.get_by_text("Only curated").wait_for()
                page.locator(".services").get_by_text("Available").first.wait_for()
                assert page.locator(".t td.num", has_text="$0.").count() >= 1
                assert page.locator(".donut").count() == 2
                page.get_by_role("button", name="Show all sources").click()
                page.locator('.eda [data-key="crop"]').select_option(index=1)
                page.locator(".eda .sub").get_by_text("of the total").wait_for()
                page.get_by_role("button", name="Clear filters").click()
                page.locator(".eda .sub").get_by_text("of the total").wait_for(state="detached")
                page.locator('a[href="#/sources"]').first.click()
                select_sample(page, 40)
                page.get_by_role("button", name="Open Calibration").click()
                grade_calibration(page)
                assert app.state.active_policy_version is None
            locked = tmp_path / "calibration" / "pilot" / "locked.yaml"
            monkeypatch.setattr(app_config.pipeline, "config_path", locked)
            with serve(StaticFiles(directory=frontend, html=True), page, 5173), serve(app, page, 8000):
                assert app.state.active_policy_version
                page.goto("http://127.0.0.1:5173/#/newbatch")
                page.reload()
                select_sample(page, 4)
                run_batch(page, "production")
                assert not errors
            locked.write_text(locked.read_text() + "\n# modified after Final\n")
            with serve(StaticFiles(directory=frontend, html=True), page, 5173), serve(app, page, 8000):
                assert app.state.active_policy_version is None
        except Exception:
            print(errors, page.locator("body").inner_text()[:1200])
            raise
        finally:
            browser.close()
