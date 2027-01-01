"""Drive the local console and API together with only the model provider replaced."""

import base64
import hashlib
import json
import os
import re
import socket
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import duckdb
import psycopg
import pytest
import uvicorn
import yaml
from openai.resources import AsyncModels
from openai.types import Model
from provider_batch_fake import pipeline_config, write_pipeline
from pydantic import SecretStr
from pydantic_ai.models.openai import OpenAIResponsesModel
from starlette.staticfiles import StaticFiles
from test_calibration import Workspace

from src.app_config import app_config
from src.audits.schema import AuditGrade
from src.main import app
from src.reviews.schema import ReviewEvidence, ReviewItem
from src.runs.checkpoints import Checkpoints
from src.runs.schema import RunCheckpoint, RunRequest, RunSummary
from src.translation.schema import TranslatedPair
from src.validation.schema import PairVerdict, VerdictRoute, VerdictStatus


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
        return Model(id=model, object="model", created=0, owned_by="openai")

    monkeypatch.setattr("src.pipeline.runtime.build_models", build_fakes)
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
                # Switch to table view.
                page.get_by_role("button", name="Table view").click()
                page.locator(".viewer-table").wait_for()
                page.locator(".viewer-table thead th").first.wait_for()
                # Verify table columns.
                page.locator(".viewer-table thead").get_by_text("Pair ID", exact=True).wait_for()
                page.locator(".viewer-table thead").get_by_text("Question", exact=True).wait_for()
                page.locator(".viewer-table thead").get_by_text("Answer", exact=True).wait_for()
                # Navigate to page 2 in table mode.
                page.get_by_role("button", name="Next page").click()
                page.locator(".viewer").get_by_text("Page 2 of").wait_for()
                page.locator(".viewer-table tbody tr").first.get_by_text("11", exact=True).wait_for()
                # Switch back to reader view, should stay on page 2.
                page.get_by_role("button", name="Reader view").click()
                page.locator(".viewer article").first.wait_for()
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
                assert app.state.runtimes.current.active_policy_version is None
            locked = tmp_path / "calibration" / "pilot" / "locked.yaml"
            monkeypatch.setattr(app_config.pipeline, "config_path", locked)
            with serve(StaticFiles(directory=frontend, html=True), page, 5173), serve(app, page, 8000):
                assert app.state.runtimes.current.active_policy_version
                page.goto("http://127.0.0.1:5173/#/newbatch")
                page.reload()
                select_sample(page, 4)
                run_batch(page, "production")
                assert not errors
            locked.write_text(locked.read_text() + "\n# modified after Final\n")
            with serve(StaticFiles(directory=frontend, html=True), page, 5173), serve(app, page, 8000):
                assert app.state.runtimes.current.active_policy_version is None
        except Exception:
            print(errors, page.locator("body").inner_text()[-1600:])
            raise
        finally:
            browser.close()


def test_batch_gate_console(tmp_path, monkeypatch):
    """The Batches screen runs the gate on a completed run and shows the report."""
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
        return Model(id=model, object="model", created=0, owned_by="openai")

    monkeypatch.setattr("src.pipeline.runtime.build_models", build_fakes)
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
                select_sample(page, 4)
                page.get_by_role("button", name="Trial run", exact=True).click()
                run_batch(page, "trial run")

                page.get_by_role("link", name="Batches").click()
                page.locator('tr[data-act="report_open"]').first.wait_for()
                page.locator('tr[data-act="report_open"]').first.click()
                page.get_by_role("button", name="Run batch gate").wait_for()
                page.get_by_text("Not run", exact=True).first.wait_for()
                page.get_by_role("button", name="Run batch gate").click()
                page.get_by_text("Ready for audit", exact=True).first.wait_for()
                checks = page.locator('section.card:has-text("Deterministic checks") tbody tr')
                assert checks.count() == 4
                assert page.get_by_text("Pass", exact=True).count() >= 4
                page.get_by_text("Every pair has a final outcome").wait_for()
                page.get_by_text("No incorrect merges").wait_for()
                # Without a database the report also shows the two audit results with the missing-URL reason.
                audit_card = page.locator('section.card:has-text("Blind audit")')
                audit_card.wait_for()
                assert audit_card.locator("tbody tr").count() == 2
                assert audit_card.locator("tbody tr", has_text="REVIEW_DATABASE_URL").count() == 2

                # A verdict changed after the run blocks the next gate run.
                artifact = tmp_path / "api-runs" / "dry_run" / "e2e_trial-run" / "validations.jsonl"
                lines = [json.loads(line) for line in artifact.read_text(encoding="utf-8").splitlines()]
                for line in lines:
                    line["status"] = "pending"
                artifact.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
                page.get_by_role("button", name="Run batch gate").click()
                page.get_by_text("Blocked", exact=True).first.wait_for()
                page.get_by_text("pending human review").first.wait_for()
                assert page.locator(".timeline .ev").count() == 2
            assert not errors
        except Exception:
            print(errors, page.locator("body").inner_text()[-1600:])
            raise
        finally:
            browser.close()


class Console:
    """A Chromium page on the console and the API.

    The test can stop and start the API again on the same console origin.
    """

    def __init__(self, driver, timeout=15000):
        self.driver = driver
        self.timeout = timeout
        self.errors = []
        self.page = None
        self._servers = ExitStack()
        self._api = ExitStack()

    def __enter__(self):
        frontend = Path(__file__).resolve().parents[3] / "frontend"
        browser = self.driver.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        self._servers.callback(browser.close)
        try:
            page = browser.new_page()
            self.page = page
            page.set_default_timeout(self.timeout)
            page.route("https://**/*", lambda route: route.abort())
            page.on("pageerror", lambda error: self.errors.append(str(error)))
            self._servers.enter_context(serve(StaticFiles(directory=frontend, html=True), page, 5173))
            self.start_api()
        except BaseException:
            self._api.close()
            self._servers.close()
            raise
        return self

    def start_api(self):
        """Serve the API on the console origin."""
        self._api.enter_context(serve(app, self.page, 8000))

    def stop_api(self):
        """Stop the API server. The page keeps the route of the console origin."""
        self._api.close()
        self._api = ExitStack()

    def __exit__(self, *exc_info):
        self.stop_api()
        self._servers.close()
        return False


@pytest.fixture
def raw_console(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    path = tmp_path / "raw.yaml"
    path.write_text("app: {data_dir: data}\n", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    with playwright.sync_playwright() as driver, Console(driver) as console:
        try:
            yield console.page
            assert not console.errors
        except Exception:
            print(console.errors, console.page.locator("body").inner_text()[-1600:])
            raise


@pytest.mark.parametrize("with_images", [False, True], ids=["qa_only", "published"])
def test_raw_ingestion_console(tmp_path, raw_console, with_images):
    page = raw_console
    csv_path = tmp_path / "qa_custom.csv"
    csv_path.write_text(
        "qa_id,question,answer,image_id,split,question_category,original_note\n"
        "q1,Which crop?,Tomato,leaf.png,train,Plant,keep me\n"
        "q2,Which disease?,,leaf.png,train,Disease,blank answer\n",
        encoding="utf-8",
    )
    metadata = tmp_path / "metadata.json"
    metadata.write_text(
        '[{"image_id":"leaf.png","crop":"Tomato","disease":"Blight",'
        '"category":"Fungal","severity":"Mild","split_group_id":"leaf-1"}]',
        encoding="utf-8",
    )
    uploads = [metadata, csv_path]
    if with_images:
        image_path = tmp_path / "leaf.png"
        image_path.write_bytes(b"invalid image")
        uploads.append(image_path)

    page.goto("http://127.0.0.1:5173/#/sources")
    page.get_by_role("button", name="Add raw source").click()
    page.locator('input[name="name"]').fill("qa_e2e")
    page.locator('input[name="revision"]').fill("v1")
    page.locator('input[name="provenance"]').fill("Field survey")
    page.locator('input[type="file"]').set_input_files(uploads)
    page.get_by_role("button", name="Ingest to Bronze").click()
    page.locator("#table-profiles", has_text="original_note").wait_for()
    assert page.locator('[name="qa_table"]').input_value() == "qa_custom.csv"
    page.locator('[name="metadata_table"]').select_option("metadata.json")
    page.get_by_role("button", name="Build Silver").click()
    page.locator("#silver-results", has_text="missing answer").wait_for()
    page.locator('[name="curate_license"]').fill("CC BY 4.0")
    publish = page.get_by_role("button", name="Publish curated dataset")
    assert publish.is_disabled()
    page.locator('[name="rights_confirmed"]').check()
    publish.click()
    page.get_by_role("button", name="Open in Sources").click()
    page.wait_for_url("**/#/sources")
    page.reload()
    row = page.locator('tr[data-raw-source="qa_e2e/v1"]')
    row.get_by_text("Ingested", exact=True).wait_for()
    row.get_by_text("Not requested", exact=True).wait_for()
    if with_images:
        row.get_by_role("button", name="Verify", exact=True).click()
        row.get_by_text("Failed", exact=True).wait_for()
        row.get_by_text("unsupported image header", exact=False).wait_for()
    else:
        assert row.get_by_role("button", name="Verify", exact=True).count() == 0
    row.get_by_role("button", name="Explore").click()
    page.locator("#silver-results", has_text="Published").wait_for()
    page.get_by_role("button", name="Back to Sources").click()
    row.get_by_role("button", name="Manifest").click()
    page.locator(".manifest-viewer .raw-manifest", has_text='"qa_e2e"').wait_for()


def add_table_source(page, name, revision, table):
    page.get_by_role("button", name="Add raw source").click()
    page.locator('input[name="name"]').fill(name)
    page.locator('input[name="revision"]').fill(revision)
    page.locator('input[type="file"]').set_input_files(table)
    page.locator(".raw-files", has_text=table.name).wait_for()
    page.get_by_role("button", name="Ingest to Bronze").click()
    page.locator("#table-profiles", has_text=table.name).wait_for()
    page.get_by_role("button", name="Back to Sources").click()


def test_raw_form_keeps_files_picked_during_a_background_render(tmp_path, raw_console):
    page = raw_console
    page.goto("http://127.0.0.1:5173/#/addsource")
    table = tmp_path / "labels.csv"
    table.write_text("photo,crop\n001,Rice\n", encoding="utf-8")
    with page.expect_file_chooser() as chooser:
        page.locator("label.drop").click()
    # A late API response redraws the page while the file dialog is open.
    page.evaluate("render()")
    chooser.value.set_files(table)
    page.locator(".raw-files", has_text="labels.csv").wait_for()
    assert page.locator(".raw-files li").count() == 1


def test_raw_navigation_recovers_from_a_cached_ingestion_script(tmp_path, raw_console):
    page = raw_console

    # The previous console registered a different form and had no Bronze explorer.
    def serve_legacy_script(route):
        route.fulfill(content_type="application/javascript", body="SCREENS.addsource = {title: 'Add source'};")

    sources = "http://127.0.0.1:5173/#/sources"
    table = tmp_path / "labels.csv"
    table.write_text("photo,crop\n001,Rice\n", encoding="utf-8")
    page.route("**/screens/add-source.js*", serve_legacy_script, times=1)
    page.goto(sources)
    add_table_source(page, "labels", "v1", table)

    page.route("**/screens/add-source.js*", serve_legacy_script, times=1)
    page.goto(sources)
    page.locator('tr[data-raw-source="labels/v1"]').get_by_role("button", name="Explore").click()
    page.locator("#table-profiles", has_text="labels.csv").wait_for()
    assert page.locator('[name="qa_source"]').input_value() == "labels/v1"


def test_raw_console_remaps_independent_metadata_revisions(tmp_path, raw_console):
    page = raw_console
    page.goto("http://127.0.0.1:5173/#/sources")
    table = tmp_path / "data.csv"
    for name, revision, rows in [
        ("qa", "v1", "image_id,ref,question,answer\nleaf.png,001,Crop?,Rice\n"),
        ("labels", "v1", "code,disease\n001,Rust\n"),
        ("labels", "v2", "code,disease\n001,Blast\n"),
    ]:
        table.write_text(rows, encoding="utf-8")
        add_table_source(page, name, revision, table)

    page.locator('tr[data-raw-source="qa/v1"]').get_by_role("button", name="Explore").click()
    source = page.locator('[name="metadata_source"]')
    metadata = page.locator('[name="metadata_table"]')
    qa_key = page.locator('[name="qa_key"]')
    metadata_key = page.locator('[name="metadata_key"]')
    results = page.locator("#silver-results")
    for revision, disease in [("v1", "Rust"), ("v2", "Blast")]:
        source.select_option(f"labels/{revision}")
        metadata.select_option("data.csv")
        qa_key.select_option("ref")
        metadata_key.select_option("code")
        page.get_by_role("button", name="Build Silver").click()
        results.get_by_text(disease, exact=True).wait_for()
        rights = results.locator("label.check").inner_text()
        assert "qa/v1" in rights and f"labels/{revision}" in rights
    page.reload()
    first = results.locator("tr[data-silver-run]", has_text="labels/v1")
    first.get_by_role("button", name="Remap", exact=True).click()
    page.wait_for_function("""() => document.querySelector('[name="metadata_key"]')?.value === "code" """)
    assert source.input_value() == "labels/v1"
    assert metadata.input_value() == "data.csv"
    assert qa_key.input_value() == "ref"
    page.get_by_role("button", name="Build Silver").click()
    results.get_by_text("Rust", exact=True).wait_for()
    assert results.locator("tr[data-silver-run]").count() == 3


def test_raw_console_blocks_a_failed_metadata_load_and_switches_qa(tmp_path, raw_console):
    page = raw_console
    page.goto("http://127.0.0.1:5173/#/sources")
    table = tmp_path / "pairs.csv"
    table.write_text("question,answer,image_id\nCrop?,Rice,image.png\n")
    for name in ("qa", "other"):
        add_table_source(page, name, "v1", table)
    page.locator('tr[data-raw-source="qa/v1"]').get_by_role("button", name="Explore").click()
    metadata = page.locator('[name="metadata_source"]')
    build = page.get_by_role("button", name="Build Silver")
    page.route("**/sources/other/v1/profile", lambda route: route.abort(), times=1)
    metadata.select_option("other/v1")
    page.locator("#silver-builder [role=alert]").wait_for()
    assert build.is_disabled()
    metadata.select_option("qa/v1")
    assert build.is_enabled()
    # A response for the previous revision must not overwrite the selection.
    pending = []
    page.route("**/sources/other/v1/profile", pending.append, times=1)
    with page.expect_request("**/sources/other/v1/profile"):
        metadata.select_option("other/v1")
    assert build.is_disabled()
    metadata.select_option("qa/v1")
    with page.expect_response("**/sources/other/v1/profile"):
        pending[0].fulfill(json={"tables": [{"filename": "stale.csv", "columns": []}]})
    assert build.is_enabled()
    assert page.locator('[name="metadata_table"] option[value="stale.csv"]').count() == 0
    page.locator('[name="qa_source"]').select_option("other/v1")
    page.wait_for_url("**/#/explore?name=other&revision=v1")
    page.locator("#table-profiles", has_text="pairs.csv").wait_for()
    assert metadata.input_value() == "other/v1"


def test_add_source_clears_draft_after_success_and_keeps_it_after_failure(tmp_path, raw_console):
    page = raw_console
    table = tmp_path / "pairs.csv"
    table.write_text("question,answer\nCrop?,Rice\n", encoding="utf-8")

    page.goto("http://127.0.0.1:5173/#/sources")
    page.get_by_role("button", name="Add raw source").click()
    page.locator('input[name="name"]').fill("draft_test")
    page.locator('input[name="revision"]').fill("v1")
    page.locator('input[name="license"]').fill("CC BY 4.0")
    page.locator('input[name="provenance"]').fill("Field survey")
    page.locator('input[type="file"]').set_input_files(table)
    page.locator(".raw-files", has_text="pairs.csv").wait_for()

    page.route("**/api/v1/ingestion/runs", lambda route: route.fulfill(status=500, json={"detail": "boom"}), times=1)
    page.get_by_role("button", name="Ingest to Bronze").click()
    page.locator('[role="alert"]', has_text="boom").wait_for()
    assert page.locator('input[name="name"]').input_value() == "draft_test"
    assert page.locator('input[name="provenance"]').input_value() == "Field survey"
    assert page.locator(".raw-files li").count() == 1

    page.get_by_role("button", name="Ingest to Bronze").click()
    page.locator("#table-profiles", has_text="pairs.csv").wait_for()
    page.go_back()
    page.locator('input[name="name"]').wait_for()
    assert page.locator('input[name="name"]').input_value() == ""
    assert page.locator('input[name="revision"]').input_value() == "v1"
    assert page.locator('input[name="license"]').input_value() == ""
    assert page.locator('input[name="provenance"]').input_value() == ""
    assert page.locator(".raw-files").count() == 0


def test_live_input_preserves_ime_composition(raw_console):
    page = raw_console
    page.goto("http://127.0.0.1:5173/#/addsource")
    field = page.locator('input[name="name"]')
    field.click()
    page.evaluate("""() => { window.__imeField = document.querySelector('input[name="name"]'); }""")

    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.imeSetComposition", {"text": "a", "selectionStart": 1, "selectionEnd": 1})
    assert page.evaluate("""() => document.querySelector('input[name="name"]') === window.__imeField""")
    assert page.evaluate("() => S.add.name") == "a"

    cdp.send("Input.imeSetComposition", {"text": "â", "selectionStart": 1, "selectionEnd": 1})
    assert page.evaluate("""() => document.querySelector('input[name="name"]') === window.__imeField""")
    assert field.input_value() == "â"

    cdp.send("Input.insertText", {"text": "â"})
    assert field.input_value() == "â"
    assert page.evaluate("() => S.add.name") == "â"
    page.locator("h1", has_text="â / v1").wait_for()

    # Also verify the reverse event order (compositionend before final input).
    page.evaluate("""() => {
      const el = document.querySelector('input[name="provenance"]');
      el.value = 'trồng';
      el.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: 'trồng' }));
      el.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: false, data: 'trồng' }));
    }""")
    assert page.locator('input[name="provenance"]').input_value() == "trồng"
    assert page.evaluate("() => S.add.provenance") == "trồng"


def test_click_during_ime_composition_reaches_its_target(raw_console):
    page = raw_console
    page.goto("http://127.0.0.1:5173/#/addsource")
    cdp = page.context.new_cdp_session(page)

    def compose_then_press(field, target):
        page.locator(field).click()
        cdp.send("Input.imeSetComposition", {"text": "abc", "selectionStart": 3, "selectionEnd": 3})
        box = page.locator(target).bounding_box()
        page.mouse.move(box["x"] + 10, box["y"] + 10)
        page.mouse.down()
        page.wait_for_timeout(80)
        page.mouse.up()

    compose_then_press('input[name="name"]', 'input[name="provenance"]')
    page.locator("h1", has_text="abc / v1").wait_for()
    assert page.evaluate("() => document.activeElement.name") == "provenance"

    compose_then_press('input[name="provenance"]', 'input[type="checkbox"]')
    page.wait_for_function("() => S.add.train_only && S.add.provenance === 'abc'")


def test_dataset_rename_and_delete_dialogs(tmp_path, raw_console):
    """Rename accepts Vietnamese and HTML-like text; delete confirms and refreshes."""
    import duckdb

    parquet_path = tmp_path / "curated.parquet"
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT 'a' AS qa_id, 'img' AS image_id, 'grp' AS split_group_id, 'train' AS split,
                   'diagnosis' AS question_category, 'What?' AS question, 'Answer' AS answer,
                   'tea' AS crop, 'rust' AS disease, 'disease' AS category, 'mild' AS severity
        """).write_parquet(str(parquet_path))

    page = raw_console
    page.goto("http://127.0.0.1:5173/#/sources")
    page.locator('input[type="file"]:enabled').set_input_files(parquet_path)
    page.locator(".p-side").get_by_text("Samples by split").wait_for()

    # Rename with Vietnamese and HTML-like characters.
    page.get_by_role("button", name="Rename curated").click()
    dialog = page.locator(".source-dialog")
    dialog.wait_for()
    name_input = dialog.locator('input[name="name"]')
    name_input.fill("<b>lúa</b> tháng 12")
    dialog.get_by_role("button", name="Save").click()
    dialog.wait_for(state="hidden")
    # The name is escaped in the card, not rendered as HTML.
    page.locator(".sq-t", has_text="<b>lúa</b> tháng 12").wait_for()
    assert page.locator(".sq-t b").count() == 0

    # Cancel delete keeps the dataset.
    page.get_by_role("button", name="Delete <b>lúa</b> tháng 12").click()
    dialog.wait_for()
    dialog.get_by_role("button", name="Cancel").click()
    dialog.wait_for(state="hidden")
    assert page.locator(".sq").count() == 2  # dataset card + import card

    # Confirm delete removes the dataset.
    page.get_by_role("button", name="Delete <b>lúa</b> tháng 12").click()
    dialog.wait_for()
    dialog.get_by_role("button", name="Delete", exact=True).click()
    dialog.wait_for(state="hidden")
    page.locator(".sq", has_text="Import Parquet").wait_for()
    assert page.locator(".sq-t", has_text="lúa").count() == 0


def test_source_edit_and_delete_dialogs(tmp_path, raw_console):
    """Edit persists licence, provenance and notes; delete removes the source."""
    page = raw_console
    table = tmp_path / "pairs.csv"
    table.write_text("question,answer\nCrop?,Rice\n", encoding="utf-8")
    page.goto("http://127.0.0.1:5173/#/sources")
    add_table_source(page, "qa", "v1", table)

    row = page.locator('tr[data-raw-source="qa/v1"]')
    row.get_by_role("button", name="Edit qa/v1").click()
    dialog = page.locator(".source-dialog")
    dialog.wait_for()
    dialog.locator('input[name="license"]').fill("CC BY 4.0")
    dialog.locator('input[name="provenance"]').fill("Field survey")
    dialog.locator('textarea[name="notes"]').fill("Keep this batch.")
    dialog.get_by_role("button", name="Save").click()
    dialog.wait_for(state="hidden")

    # The values persist after reload.
    page.reload()
    row = page.locator('tr[data-raw-source="qa/v1"]')
    row.get_by_text("CC BY 4.0").wait_for()
    row.get_by_text("Field survey").wait_for()
    row.get_by_text("Keep this batch.").wait_for()

    # Cancel delete keeps the source.
    row.get_by_role("button", name="Delete qa/v1").click()
    dialog.wait_for()
    dialog.get_by_role("button", name="Cancel").click()
    dialog.wait_for(state="hidden")
    assert page.locator('tr[data-raw-source="qa/v1"]').count() == 1

    # Confirm delete removes the source.
    row.get_by_role("button", name="Delete qa/v1").click()
    dialog.wait_for()
    dialog.get_by_role("button", name="Delete", exact=True).click()
    dialog.wait_for(state="hidden")
    assert page.locator('tr[data-raw-source="qa/v1"]').count() == 0


def test_blocked_source_delete_explains_the_reference_and_restores_focus(tmp_path, raw_console):
    """The dialog shows the 409 reason. The source is free after its dataset is deleted."""
    page = raw_console
    table = tmp_path / "pairs.csv"
    table.write_text(
        "qa_id,question,answer,question_category,image_id,crop,disease,category,severity,split_group_id,split\n"
        "q1,Crop?,Rice,Plant,a.png,Rice,Blast,Fungal,Mild,g1,train\n",
        encoding="utf-8",
    )
    page.goto("http://127.0.0.1:5173/#/sources")
    add_table_source(page, "qa", "v1", table)
    dataset_id = page.evaluate("""async () => {
        const path = '/sources/qa/v1';
        const profile = await pipeline.requestIngestion(path + '/profile');
        const run = await pipeline.requestIngestion(path + '/silver',
            { method: 'POST', body: { table: 'pairs.csv', columns: profile.tables[0].suggestions } });
        const dataset = await pipeline.requestIngestion(path + '/curate',
            { method: 'POST', body: { run_id: run.run_id, license: 'CC BY 4.0', rights_confirmed: true } });
        return dataset.dataset_id;
    }""")
    page.reload()
    dialog = page.locator(".source-dialog")
    delete_source = page.locator('[data-id="source-delete-qa/v1"]')
    delete_source.click()
    dialog.get_by_role("button", name="Delete", exact=True).click()
    dialog.get_by_role("alert").get_by_text(dataset_id).wait_for()
    assert dialog.is_visible()

    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden")
    page.wait_for_function("document.activeElement?.dataset.id === 'source-delete-qa/v1'")

    page.locator(f'[data-id="dataset-delete-{dataset_id}"]').click()
    dialog.get_by_role("button", name="Delete", exact=True).click()
    dialog.wait_for(state="hidden")
    page.wait_for_function("document.activeElement?.textContent === 'Curated datasets'")

    delete_source.click()
    dialog.get_by_role("button", name="Delete", exact=True).click()
    dialog.wait_for(state="hidden")
    page.wait_for_function("document.activeElement?.textContent === 'Raw sources'")
    assert page.locator('tr[data-raw-source="qa/v1"]').count() == 0


SETTINGS_ENV_KEY = "fake-env-key"
SETTINGS_CONSOLE_URL = "http://127.0.0.1:5173"
SETTINGS_SCREEN_URL = SETTINGS_CONSOLE_URL + "/#/settings"
SETTINGS_YAML = "settings.yaml"
SETTINGS_API = "**/api/v1/settings/models"
SETTINGS_OPTIONS = {
    "gpt-6-luna": {"model": "openai:gpt-6-luna", "settings": {"thinking": "low"}},
    "gpt-6-sol": {"model": "openai:gpt-6-sol", "settings": {"thinking": "high"}},
    "gpt-5.5": {"model": "openai:gpt-5.5", "settings": {"thinking": "low"}},
}
PRODUCTION_LINE = "Production needs the models of the locked configuration. Another choice turns production off."


def settings_config(tmp_path, model_options=None):
    """A YAML file with one provider, a translation model, one judge role, and model options."""
    return {
        "app": {"data_dir": str(tmp_path)},
        "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
        "models": {
            "translation": {"model": "openai:gpt-6-luna", "settings": {"thinking": "low"}},
            "judge_a": {"model": "openai:gpt-5.5", "settings": {"thinking": "low"}},
        },
        "model_options": SETTINGS_OPTIONS if model_options is None else model_options,
        "glossary": {"path": "names.csv", "version": "v1"},
        "translation": {"source": "pairs.parquet", "policy_version": "draft", "prompt": "Translate."},
        "translation_rules": {"english_words": ["leaf"]},
        "validation": {"judge_roles": ["judge_a"], "policy_version": "draft", "judge_prompt": "Judge."},
    }


@contextmanager
def serve_settings_console(tmp_path, monkeypatch, config):
    """Serve a console page with the given settings YAML and an environment key."""
    playwright = pytest.importorskip("playwright.sync_api")
    path = tmp_path / SETTINGS_YAML
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr(SETTINGS_ENV_KEY))
    with playwright.sync_playwright() as driver, Console(driver, timeout=10000) as console:
        try:
            yield console
            assert not console.errors
        except Exception:
            print(console.errors, console.page.locator("body").inner_text()[-1600:])
            raise


@pytest.fixture
def settings_console(tmp_path, monkeypatch, request):
    """A console page with a Settings YAML and an environment key.

    Indirect param overrides model_options: absent for the default options, {} for none.
    """
    model_options = getattr(request, "param", None)
    config = settings_config(tmp_path, model_options=model_options)
    with serve_settings_console(tmp_path, monkeypatch, config) as console:
        yield console


@pytest.fixture
def settings_console_no_judge_model(tmp_path, monkeypatch):
    """A console page where the judge role has no YAML model, so its first entry is Not set."""
    config = settings_config(tmp_path)
    del config["models"]["judge_a"]
    with serve_settings_console(tmp_path, monkeypatch, config) as console:
        yield console


def open_settings(page):
    """Open the Settings screen by its route and wait for its selects."""
    page.goto(SETTINGS_SCREEN_URL)
    page.get_by_label("Translation model").wait_for()


def select_labels(select):
    return select.locator("option").all_text_contents()


def test_settings_screen_has_one_select_per_role_with_options_and_no_key_fields(settings_console):
    page = settings_console.page
    open_settings(page)

    translation_options = select_labels(page.get_by_label("Translation model"))
    assert translation_options[0] == "YAML file (openai:gpt-6-luna)"
    assert translation_options[1:] == ["gpt-6-luna", "gpt-6-sol", "gpt-5.5"]

    judge_options = select_labels(page.get_by_label("Judge a model"))
    assert judge_options[0] == "YAML file (openai:gpt-5.5)"
    assert judge_options[1:] == ["gpt-6-luna", "gpt-6-sol", "gpt-5.5"]

    page.get_by_text(PRODUCTION_LINE).wait_for()

    # No field for a key, a base URL, a price or a thinking level.
    assert page.get_by_label("API key").count() == 0
    assert page.get_by_label("Base URL").count() == 0
    assert page.get_by_text("Input price").count() == 0
    assert page.get_by_text("Output price").count() == 0
    assert page.get_by_label("Translation thinking").count() == 0
    assert page.get_by_label("Judge a thinking").count() == 0


def test_settings_pick_a_model_and_save_it_survives_a_reload(settings_console):
    page = settings_console.page
    open_settings(page)

    page.get_by_label("Translation model").select_option(label="gpt-6-sol")
    page.get_by_role("button", name="Save settings").click()
    page.get_by_text("Settings saved. New runs use them.").wait_for()

    page.reload()
    page.get_by_label("Translation model").wait_for()
    assert page.get_by_label("Translation model").input_value() == "gpt-6-sol"


def test_settings_refused_save_shows_the_reason_and_keeps_the_choices(settings_console):
    page = settings_console.page
    open_settings(page)

    # Both roles pick the same option, so the judge model equals the translation model.
    page.get_by_label("Translation model").select_option(label="gpt-6-sol")
    page.get_by_label("Judge a model").select_option(label="gpt-6-sol")
    page.get_by_role("button", name="Save settings").click()

    alert = page.get_by_role("alert")
    alert.get_by_text("judge_a").wait_for()
    assert page.get_by_label("Translation model").input_value() == "gpt-6-sol"
    assert page.get_by_label("Judge a model").input_value() == "gpt-6-sol"


def test_settings_selects_and_button_are_disabled_while_a_save_runs(settings_console):
    from playwright.sync_api import expect

    page = settings_console.page
    held = []

    def hold_put(route):
        if route.request.method == "PUT":
            held.append(route)
            return
        route.fallback()

    page.route(SETTINGS_API, hold_put)
    open_settings(page)
    page.get_by_label("Translation model").select_option(label="gpt-6-sol")

    with page.expect_request(lambda request: request.method == "PUT"):
        page.get_by_role("button", name="Save settings").click()
    assert len(held) == 1

    expect(page.get_by_label("Translation model")).to_be_disabled()
    expect(page.get_by_label("Judge a model")).to_be_disabled()
    expect(page.get_by_role("button", name="Save settings")).to_be_disabled()

    body = held[0].request.post_data_json
    answer = {
        "options": list(SETTINGS_OPTIONS),
        "roles": [
            {
                "role": "translation",
                "choice": body["choices"]["translation"],
                "yaml_model": "openai:gpt-6-luna",
            },
            {"role": "judge_a", "choice": None, "yaml_model": "openai:gpt-5.5"},
        ],
    }
    held[0].fulfill(status=200, json=answer)
    expect(page.get_by_label("Translation model")).to_be_enabled()
    expect(page.get_by_role("button", name="Save settings")).to_be_enabled()
    expect(page.get_by_label("Translation model")).to_have_value("gpt-6-sol")


@pytest.mark.parametrize("settings_console", [{}], indirect=True)
def test_settings_without_options_says_to_add_models_to_model_options(settings_console):
    page = settings_console.page
    open_settings(page)

    page.get_by_text("Add models to model_options in the YAML file.").wait_for()


def test_settings_role_without_a_yaml_model_shows_not_set_as_its_first_entry(settings_console_no_judge_model):
    page = settings_console_no_judge_model.page
    open_settings(page)

    judge_options = select_labels(page.get_by_label("Judge a model"))
    assert judge_options[0] == "Not set"
    assert judge_options[1:] == ["gpt-6-luna", "gpt-6-sol", "gpt-5.5"]


def test_console_prompt_versioning_and_production_activation(tmp_path, monkeypatch):
    """Version a prompt on #/prompts, calibrate with it, activate production live, and follow run links."""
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
        return Model(id=model, object="model", created=0, owned_by="openai")

    monkeypatch.setattr("src.pipeline.runtime.build_models", build_fakes)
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
                # The YAML prompts are discovered as v1 of each family.
                page.goto("http://127.0.0.1:5173/#/prompts")
                page.get_by_role("tab", name="Translation", exact=True).wait_for()
                page.locator("[data-version='1']", has_text="v1").first.wait_for()
                page.get_by_role("tab", name="Validation", exact=True).click()
                page.locator("[data-version='1']", has_text="v1").first.wait_for()
                page.get_by_role("tab", name="Translation", exact=True).click()

                # Create v2 of the translation prompt and compare it against v1.
                page.locator('textarea[name="content"]').fill("Translate carefully.\nKeep the glossary terms.")
                page.locator('input[name="note"]').fill("Clearer wording")
                page.get_by_role("button", name="Create", exact=True).click()
                page.locator("[data-version='2']", has_text="v2").first.wait_for()
                page.get_by_label("Compare from").select_option("1")
                page.get_by_label("Compare to").select_option("2")
                page.locator(".diff-line.add", has_text="Keep the glossary terms.").wait_for()
                page.locator(".diff-line.remove", has_text="Translate.").first.wait_for()

                # Activate v2 live, without an API restart.
                page.locator("[data-version='2']").get_by_role("button", name="Pick active").click()
                page.locator("[data-version='2']", has_text="ACTIVE").wait_for()

                # Calibrate with the active v2 prompt.
                page.goto("http://127.0.0.1:5173/#/sources")
                page.locator('input[type="file"]:enabled').set_input_files(tmp_path / "curated.parquet")
                page.locator(".p-side").get_by_text("Samples by split").wait_for()
                select_sample(page, 40)
                page.get_by_role("button", name="Open Calibration").click()
                page.get_by_text("Translation v2", exact=False).first.wait_for()
                grade_calibration(page)

                # Activate the locked policy for production, live.
                page.get_by_role("button", name="Activate for production").click()
                page.get_by_text("ACTIVE IN PRODUCTION", exact=False).first.wait_for()
                assert app.state.runtimes.current.active_policy_version.startswith("cal-pilot-")

                # The prompts screen shows the production strip and the separated metrics.
                page.goto("http://127.0.0.1:5173/#/prompts")
                page.get_by_role("button", name="Deactivate").wait_for()
                page.get_by_text("cal-pilot-", exact=False).first.wait_for()
                page.get_by_text("Error rate", exact=False).first.wait_for()
                page.get_by_text("Translation errors", exact=False).first.wait_for()
                page.get_by_role("tab", name="Validation", exact=True).click()
                page.get_by_text("Kappa", exact=False).first.wait_for()
                page.get_by_text("Recall", exact=False).first.wait_for()
                assert page.get_by_text("Translation errors", exact=False).count() == 0

                # A production run starts on the live policy, and its page links the prompt versions.
                page.goto("http://127.0.0.1:5173/#/newbatch")
                select_sample(page, 4)
                run_batch(page, "production")
                page.get_by_role("link", name="Translation v2").wait_for()
                page.get_by_role("link", name="Validation v1").wait_for()
                page.get_by_role("link", name="Translation v2").click()
                page.wait_for_url("**/#/prompts?kind=translation&version=2**")
                page.locator("[data-version='2']", has_text="ACTIVE").wait_for()
                page.get_by_text("Keep the glossary terms.", exact=False).first.wait_for()
            assert not errors
        except Exception:
            print(errors, page.locator("body").inner_text()[-1600:])
            raise
        finally:
            browser.close()


def select_all(page):
    """Confirm a selection of every eligible pair, so the count is exact."""
    page.locator('select[name="method"]').select_option("all")
    page.get_by_role("button", name="Preview sample").click()
    page.get_by_role("button", name="Confirm selection").click()
    page.get_by_text("Confirmed selection", exact=True).wait_for()


def test_batch_delivery_console(tmp_path, monkeypatch, provider):
    """The console offers batch delivery, sends it, and shows the batch wait and the batch prices."""
    playwright = pytest.importorskip("playwright.sync_api")
    write_pipeline(tmp_path, monkeypatch, pipeline_config(provider_batches=True, poll_seconds=0.01))

    async def retrieve(self, model):
        return Model(id=model, object="model", created=0, owned_by="openai")

    monkeypatch.setattr(AsyncModels, "retrieve", retrieve)
    provider.hold = True
    with playwright.sync_playwright() as driver, Console(driver) as console:
        page = console.page
        try:
            page.goto("http://127.0.0.1:5173/#/sources")
            page.locator('input[type="file"]:enabled').set_input_files(tmp_path / "pairs.parquet")
            page.locator(".p-side").get_by_text("Samples by split").wait_for()
            select_all(page)
            page.get_by_role("button", name="Trial run", exact=True).click()

            # Direct delivery is the default.
            delivery = page.locator('select[name="delivery"]')
            delivery.wait_for()
            assert delivery.input_value() == "live"

            # Batch delivery defaults the processing size to the whole selection.
            delivery.select_option("batch")
            assert page.locator('input[name="processing_size"]').input_value() == "3"
            # Switching back restores the direct default while the size was not edited.
            delivery.select_option("live")
            assert page.locator('input[name="processing_size"]').input_value() == "1"
            delivery.select_option("batch")
            assert page.locator('input[name="processing_size"]').input_value() == "3"

            page.locator('input[name="run_id"]').fill("e2e_batch")
            with page.expect_request(
                lambda request: request.method == "POST" and request.url.endswith("/api/v1/runs")
            ) as sent:
                page.get_by_role("button", name="Start trial run").click()
            assert sent.value.post_data_json["delivery"] == "batch"

            # The provider batches are held, so the run page shows the wait and not a hang.
            page.get_by_text("Waiting on the provider Batch API").wait_for()
            page.get_by_text("(in progress)").wait_for()

            provider.hold = False
            provider.release()
            page.get_by_text("Completed", exact=True).wait_for()

            # The run page labels the delivery and the batch-priced cost of each model.
            page.get_by_text("Batch delivery", exact=False).first.wait_for()
            assert page.get_by_text("at the batch rate").count() == 3
            page.get_by_text("Estimated cost $0.0012 at the batch rate").wait_for()

            # The run history shows the Batch label of the run.
            page.get_by_role("link", name="Run history").click()
            page.locator(".tag", has_text="Batch").wait_for()

            # The cost estimate follows the selected delivery and never mixes the prices.
            page.get_by_role("link", name="Trial run", exact=True).click()
            page.get_by_text("at batch prices").wait_for()
            page.locator('select[name="delivery"]').select_option("live")
            page.get_by_text("The cost estimate needs one run with token counts.").wait_for()
            assert not console.errors
        except Exception:
            print(console.errors, page.locator("body").inner_text()[-1600:])
            raise


def test_batch_delivery_option_is_disabled_without_a_batch_api(tmp_path, monkeypatch):
    """The Batch option is disabled with a hint when a model of the run has no batch API."""
    playwright = pytest.importorskip("playwright.sync_api")
    write_pipeline(tmp_path, monkeypatch, pipeline_config(provider_batches=True, poll_seconds=0.01))
    monkeypatch.setattr(OpenAIResponsesModel, "batch_max_requests", None)
    with playwright.sync_playwright() as driver, Console(driver) as console:
        page = console.page
        try:
            page.goto("http://127.0.0.1:5173/#/sources")
            page.locator('input[type="file"]:enabled').set_input_files(tmp_path / "pairs.parquet")
            page.locator(".p-side").get_by_text("Samples by split").wait_for()
            select_all(page)
            page.get_by_role("button", name="Trial run", exact=True).click()
            option = page.locator('select[name="delivery"] option[value="batch"]')
            option.wait_for(state="attached")
            assert option.is_disabled()
            assert page.locator('select[name="delivery"]').input_value() == "live"
            page.get_by_text("Batch delivery needs a batch API on every model").wait_for()
            assert not console.errors
        except Exception:
            print(console.errors, page.locator("body").inner_text()[-1600:])
            raise


# ===================== Blind audit console (contract step 3) =====================

AUDIT_PAIR_IDS = ["pair-alpha-1", "pair-alpha-2", "pair-alpha-3", "pair-alpha-4"]
AUDIT_IMAGE_IDS = ["img-beta-1", "img-beta-2", "img-beta-3", "img-beta-4"]
AUDIT_GROUP_IDS = ["group-secret-1", "group-secret-2", "group-secret-3", "group-secret-4"]
AUDIT_SECRETS = AUDIT_PAIR_IDS + AUDIT_IMAGE_IDS + AUDIT_GROUP_IDS
AUDIT_COLUMNS = (
    "qa_id, image_id, split_group_id, split, question_category, question, answer, answer_type,"
    " crop, disease, category, severity"
)
AUDIT_ENGLISH = {
    "pair-alpha-1": ("What disease affects this leaf?", "Red leaf spot."),
    "pair-alpha-2": ("Which crop is shown?", "Tea plant."),
    "pair-alpha-3": ("How severe is the damage?", "Mild."),
    "pair-alpha-4": ("How is it treated?", "Copper spray."),
}
AUDIT_VIETNAMESE = {
    "pair-alpha-1": ("Bệnh nào hại chiếc lá này?", "Đốm lá đỏ."),
    "pair-alpha-2": ("Cây nào được thể hiện?", "Cây chè."),
    "pair-alpha-3": ("Mức độ hại thế nào?", "Nhẹ."),
    "pair-alpha-4": ("Điều trị thế nào?", "Phun đồng."),
}
AUDIT_CEILING = 0.6
AUDIT_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def write_audit_source(path) -> None:
    """Four pairs with generic texts, so no text names a pair, image or group."""
    columns = ", ".join(f"{name} VARCHAR" for name in AUDIT_COLUMNS.split(", "))
    rows = [
        (
            pair_id,
            image_id,
            group_id,
            "validation",
            "diagnosis",
            AUDIT_ENGLISH[pair_id][0],
            AUDIT_ENGLISH[pair_id][1],
            None,
            "tea",
            "rust",
            "disease",
            "mild",
        )
        for pair_id, image_id, group_id in zip(AUDIT_PAIR_IDS, AUDIT_IMAGE_IDS, AUDIT_GROUP_IDS, strict=True)
    ]
    with duckdb.connect() as connection:
        connection.execute(f"CREATE TABLE pairs ({columns})")
        connection.executemany("INSERT INTO pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        connection.execute(f"COPY pairs TO '{path}' (FORMAT PARQUET)")


@pytest.fixture
def audit_console(tmp_path, monkeypatch, review_database):
    """Console and API with a small audit section, an isolated database and real image files."""
    playwright = pytest.importorskip("playwright.sync_api")
    images_root = tmp_path / "images"
    images_root.mkdir()
    for image_id in AUDIT_IMAGE_IDS:
        (images_root / image_id).write_bytes(AUDIT_PNG)
    source = tmp_path / "curated.parquet"
    write_audit_source(source)
    config_path = tmp_path / "pilot.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "app": {"data_dir": str(tmp_path / "data")},
                "validation": {
                    "policy_version": "val-v1",
                    "judge_roles": ["judge_a"],
                    "judge_prompt": "Judge.",
                    "images_root": str(images_root),
                },
                "audit": {
                    "confidence": 0.95,
                    "group_1": {"ceiling": AUDIT_CEILING, "sample_size": 2},
                    "group_2": {"ceiling": AUDIT_CEILING, "sample_size": 2},
                    "double_graded_share": 0.5,
                    "max_samples": 2,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    with playwright.sync_playwright() as driver, Console(driver) as console:
        page = console.page
        page.goto("http://127.0.0.1:5173/#/sources")
        page.locator('input[type="file"]:enabled').set_input_files(source)
        page.locator(".p-side").get_by_text("Samples by split").wait_for()
        select_sample(page, 4)
        env = SimpleNamespace(page=page, console=console, tmp_path=tmp_path, images_root=images_root)
        try:
            yield env
            assert not console.errors
        except Exception:
            print(console.errors, page.locator("body").inner_text()[-1600:])
            raise


def audit_selection(env) -> tuple[str, list]:
    """The selection id and curated pairs of the imported dataset, through the app's own service."""
    datasets = env.tmp_path / "data" / "datasets"
    selection_file = next(p for p in datasets.glob("*.json") if "pair_ids" in json.loads(p.read_text()))
    _, pairs = app.state.datasets.load_selection_pairs(selection_file.stem)
    return selection_file.stem, pairs


def make_audit_verdicts(env, run_id) -> list:
    """Passing attempt-1 verdicts with generic Vietnamese texts that name no pair."""
    selection_id, pairs = audit_selection(env)
    verdicts = []
    for pair in pairs:
        question_vi, answer_vi = AUDIT_VIETNAMESE[pair.pair_id]
        translated = TranslatedPair(
            **pair.model_dump(),
            run_id=run_id,
            batch_id=selection_id,
            question_vietnamese=question_vi,
            answer_vietnamese=answer_vi,
            attempt=1,
        )
        verdicts.append(
            PairVerdict(
                **translated.model_dump(),
                policy_version="val-v1",
                rule_flags=[],
                judges_skipped=False,
                judge_votes=[],
                route=VerdictRoute.PASS,
                status=VerdictStatus.PASS,
            )
        )
    return verdicts


def write_audit_run(env, run_id, verdicts) -> None:
    """Write the checkpoint and stage artifacts of a finished run directly."""
    data_dir = env.tmp_path / "data"
    datasets = data_dir / "datasets"
    selection_file = next(p for p in datasets.glob("*.json") if "pair_ids" in json.loads(p.read_text()))
    selection = json.loads(selection_file.read_text())
    dataset_file = next(datasets.glob("*.parquet"))
    pair_ids = selection["pair_ids"]
    summary = RunSummary(
        run_id=run_id,
        selection_id=selection_file.stem,
        mode="dry_run",
        status="completed",
        started_at=datetime.now(UTC),
        dataset_id=dataset_file.stem,
        total_pairs=len(pair_ids),
        processing_size=2,
        policy_version=None,
    )
    request = RunRequest(
        run_id=run_id, selection_id=selection_file.stem, mode="dry_run", processing_size=2, auto_repair=False
    )
    checkpoint = RunCheckpoint(
        request=request,
        summary=summary,
        dataset_id=dataset_file.stem,
        source=dataset_file,
        pair_ids=pair_ids,
    )
    checkpoints = Checkpoints(data_dir / "api-runs")
    checkpoints.root.mkdir(parents=True, exist_ok=True)
    checkpoints.save(checkpoint)
    directory = checkpoints.root / "dry_run" / run_id
    directory.mkdir(parents=True, exist_ok=True)
    policy_bytes = json.dumps({"policy_version": "t-v1"}).encode()
    (directory / "translation-policy.json").write_bytes(policy_bytes)
    policy_sha256 = hashlib.sha256(policy_bytes).hexdigest()
    translation_fields = set(TranslatedPair.model_fields)
    rows = [TranslatedPair(**item.model_dump(include=translation_fields)) for item in verdicts]
    (directory / "translations.jsonl").write_text(
        "".join(item.model_dump_json(exclude_none=True) + "\n" for item in rows), encoding="utf-8"
    )
    (directory / "validation-policy.json").write_text(
        json.dumps({"policy_version": "val-v1", "translation_policy_sha256": policy_sha256}), encoding="utf-8"
    )
    (directory / "validations.jsonl").write_text(
        "".join(item.model_dump_json(exclude_none=True) + "\n" for item in verdicts), encoding="utf-8"
    )


def run_gate_on_batches(page, run_id) -> None:
    """Open the run's report on the Batches screen and run the gate there."""
    page.get_by_role("link", name="Batches").click()
    page.wait_for_function(
        """(runId) => {
            const rows = [...document.querySelectorAll('tr[data-act="report_open"]')];
            const row = rows.find((r) => r.innerText.includes(runId));
            const button = [...document.querySelectorAll('button')].find((b) => b.innerText.includes('Run batch gate'));
            return !!row || !!button;
        }""",
        arg=run_id,
    )
    row = page.locator('tr[data-act="report_open"]', has_text=run_id)
    if row.count():
        row.first.click()
    page.get_by_role("button", name="Run batch gate").click()


def open_blind_audit(page, run_id) -> None:
    """Run the gate and open the blind audit; the button opens this run directly."""
    run_gate_on_batches(page, run_id)
    page.get_by_text("Ready for audit", exact=True).first.wait_for()
    page.get_by_role("button", name="Open blind audit").click()
    batch = page.locator(f'[data-act="au_batch"][data-id="{run_id}"]')
    batch.wait_for()
    assert batch.get_attribute("aria-pressed") == "true"
    page.get_by_label("Your name").wait_for()


def wait_for_pair_or_state(page) -> None:
    page.wait_for_function(
        """() => {
            const text = document.body.innerText;
            return text.includes('All grades are saved')
                || text.includes('You graded every pair you can')
                || text.includes('You skipped')
                || !!document.querySelector('[data-act="au_save"]');
        }"""
    )


def wait_for_image(page) -> None:
    page.wait_for_function(
        """() => {
            const img = document.querySelector('img[data-audit-image]');
            const failed = document.body.innerText.includes('The image is not available on this machine.');
            return failed || (img && img.complete && img.naturalWidth > 0);
        }"""
    )


def start_grading(page, name) -> None:
    """Enter a name and start grading with the button, switching names when a session runs."""
    field = page.get_by_label("Your name")
    if not field.is_visible():
        page.get_by_role("button", name="Change name").click()
        field.wait_for()
    field.fill(name)
    button = page.get_by_role("button", name="Start grading")
    assert button.is_enabled()
    button.click()
    wait_for_pair_or_state(page)


def graded_count(page) -> tuple[int, int]:
    """The saved and required grades, from the head of the pair view."""
    text = page.locator(".head p.sub", has_text="graded").first.inner_text()
    match = re.search(r"(\d+) of (\d+) graded", text)
    assert match, text
    return int(match.group(1)), int(match.group(2))


def wait_for_progress(page, graded: int) -> None:
    page.wait_for_function(
        """(expected) => {
            const subs = [...document.querySelectorAll('.head p.sub')].map((p) => p.innerText).join(' ');
            const m = subs.match(/(\\d+) of (\\d+) graded/);
            const body = document.body.innerText;
            return (m && Number(m[1]) >= expected)
                || body.includes('All grades are saved')
                || body.includes('You graded every pair you can');
        }""",
        arg=graded,
    )


def toggle(page, choice) -> None:
    page.locator(f'[data-act="au_{"error" if choice == "Error" else "no_error"}"]').click()


def save_grade(page, choice="No error", note=None) -> None:
    """Select a choice and save, waiting for the image and for the progress to move."""
    wait_for_image(page)
    toggle(page, choice)
    if note is not None:
        page.get_by_label("Note").fill(note)
    save = page.get_by_role("button", name="Save grade")
    assert save.is_enabled()
    before, _ = graded_count(page)
    save.click()
    wait_for_progress(page, before + 1)


def grade_all_open(review_database, run_id, *, note_pair=None, note_text=None) -> None:
    """Grade every open item through the app's audit service, one fresh grader per item."""
    service = app.state.audits
    with psycopg.connect(review_database) as connection:
        pairs = dict(
            connection.execute("SELECT item_id::text, pair_id FROM audit_items WHERE run_id = %s", (run_id,)).fetchall()
        )
    index = 0
    while True:
        grader = f"grader-{index}"
        assignment = service.assign(run_id, grader)
        if assignment.item is None:
            return
        item_id = str(assignment.item.item_id)
        note = note_text if pairs.get(item_id) == note_pair else None
        service.save_grade(assignment.item.item_id, AuditGrade(grader=grader, has_error=False, note=note))
        index += 1


def grade_remaining(page, names) -> None:
    """Grade every open item as No error, switching names when the current grader cannot take more."""
    index = 0
    start_grading(page, names[0])
    while True:
        wait_for_pair_or_state(page)
        body = page.locator("body").inner_text()
        if "All grades are saved" in body:
            return
        if "You graded every pair you can" in body:
            index += 1
            assert index < len(names), "grades are open but no grader is left"
            start_grading(page, names[index])
            continue
        load_next = page.get_by_role("button", name="Load next pair")
        if load_next.count() and load_next.is_visible():
            load_next.click()
            continue
        save_grade(page, "No error")


def test_audit_full_flow_console(audit_console):
    """Gate, open the audit, grade as two graders with mouse and keys, gate again: Passed."""
    env = audit_console
    page = env.page
    run_id = "run-flow"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)

    # The open batch is marked with the run name, and no pair shows without a name.
    batch = page.locator(f'[data-act="au_batch"][data-id="{run_id}"]')
    assert batch.get_attribute("aria-pressed") == "true"
    assert run_id in batch.inner_text()
    assert page.get_by_role("button", name="Start grading").is_disabled()
    assert page.get_by_role("button", name="Save grade").count() == 0

    # The definition stays visible, and nothing is selected at first.
    start_grading(page, "alice")
    assert graded_count(page) == (0, 3)
    # After the start the pane shows the session instead of the name field.
    assert page.get_by_label("Your name").count() == 0
    page.get_by_text("Grading as alice", exact=False).wait_for()
    page.get_by_text("An error is a translation error only:", exact=False).wait_for()
    page.get_by_text("If the English source is wrong, or the image does not match", exact=False).wait_for()
    page.get_by_text("You cannot change a saved grade.").wait_for()
    wait_for_image(page)
    save = page.get_by_role("button", name="Save grade")
    assert save.is_disabled()
    error_toggle = page.locator('[data-act="au_error"]')
    no_error_toggle = page.locator('[data-act="au_no_error"]')
    assert "Error" in error_toggle.inner_text()
    assert "No error" in no_error_toggle.inner_text()
    assert error_toggle.get_attribute("aria-pressed") == "false"
    assert no_error_toggle.get_attribute("aria-pressed") == "false"

    # Keys do nothing while the person types in a field.
    page.get_by_label("Note").click()
    page.keyboard.press("1")
    assert error_toggle.get_attribute("aria-pressed") == "false"

    # First grade with the mouse.
    no_error_toggle.click()
    assert no_error_toggle.get_attribute("aria-pressed") == "true"
    assert save.is_enabled()
    save.click()
    wait_for_progress(page, 1)

    # Second grade with the keys: 1 selects Error, 2 moves the selection to No error.
    wait_for_pair_or_state(page)
    wait_for_image(page)
    page.keyboard.press("1")
    assert error_toggle.get_attribute("aria-pressed") == "true"
    page.keyboard.press("2")
    assert no_error_toggle.get_attribute("aria-pressed") == "true"
    save.click()
    wait_for_progress(page, 2)

    # The second grader goes through Change name; a double-graded pair needs both graders.
    page.get_by_role("button", name="Change name").click()
    page.get_by_label("Your name").wait_for()
    grade_remaining(page, ["bob", "alice"])
    page.get_by_text("Grading as bob", exact=False).wait_for()
    page.get_by_text("All grades are saved. Run the batch gate again to get the result.", exact=False).wait_for()
    # After the last grade of the sample, the batch leaves the list.
    page.wait_for_function(
        """(runId) => ![...document.querySelectorAll('[data-act="au_batch"]')]
            .some((b) => b.dataset.id === runId)""",
        arg=run_id,
    )
    page.get_by_role("button", name="Open Batches").click()

    # Run the gate again: the batch passed, with bounds and agreement.
    run_gate_on_batches(page, run_id)
    page.get_by_text("Passed", exact=True).first.wait_for()
    card = page.locator('section.card:has-text("Blind audit")')
    card.get_by_text("Error rate of pairs that passed first time").wait_for()
    card.get_by_text("Error rate of repaired and accepted pairs").wait_for()
    text = card.inner_text()
    assert re.search(r"50(\.0)?\s?%", text)
    assert re.search(r"60(\.0)?\s?%", text)
    assert re.search(r"1 pair has two grades", text)
    assert re.search(r"100(\.0)?\s?%", text)
    card.get_by_text("Kappa is undefined because all grades are the same.", exact=False).wait_for()
    card.get_by_text("This does not cover pairs that a reviewer accepted.", exact=False).wait_for()


def test_audit_open_button_and_start_button_follow_the_contract(audit_console):
    """Contract: Open blind audit opens this run, and Start grading enables once a name exists."""
    env = audit_console
    page = env.page
    run_id = "run-contract"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    run_gate_on_batches(page, run_id)
    page.get_by_text("Ready for audit", exact=True).first.wait_for()
    page.get_by_role("button", name="Open blind audit").click()

    # The button opens this run on the audit screen.
    batch = page.locator(f'[data-act="au_batch"][data-id="{run_id}"]')
    batch.wait_for()
    assert batch.get_attribute("aria-pressed") == "true"

    # Typing a name alone loads nothing; the Start grading button enables and starts grading.
    field = page.get_by_label("Your name")
    field.fill("alice")
    page.wait_for_timeout(300)
    assert page.get_by_role("button", name="Save grade").count() == 0
    button = page.get_by_role("button", name="Start grading")
    assert button.is_enabled()
    button.click()
    wait_for_pair_or_state(page)
    assert page.get_by_role("button", name="Save grade").count() == 1


def test_audit_ready_report_reason_says_what_is_missing(audit_console):
    """Contract: on the ready_for_audit report, the reason in the table says what is missing."""
    env = audit_console
    page = env.page
    run_id = "run-reason"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    run_gate_on_batches(page, run_id)
    page.get_by_text("Ready for audit", exact=True).first.wait_for()
    card = page.locator('section.card:has-text("Blind audit")')
    assert re.search(r"0 of 3 grades are saved", card.inner_text())


def test_audit_errors_block_and_list_pairs_with_notes(audit_console, review_database):
    """Enough error grades block the batch; the report lists the error pairs with their notes."""
    env = audit_console
    page = env.page
    run_id = "run-errors"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)
    start_grading(page, "alice")
    save_grade(page, "Error", note="Wrong disease name")
    grade_remaining(page, ["bob", "alice"])
    page.get_by_text("All grades are saved", exact=False).wait_for()

    run_gate_on_batches(page, run_id)
    page.get_by_text("Blocked", exact=True).first.wait_for()
    with psycopg.connect(review_database) as connection:
        error_pair = connection.execute(
            "SELECT pair_id FROM audit_items WHERE run_id = %s AND has_error IS TRUE", (run_id,)
        ).fetchone()[0]
    card = page.locator('section.card:has-text("Blind audit")')
    text = card.inner_text()
    assert error_pair in text
    assert "Wrong disease name" in text
    assert re.search(r"75(\.0)?\s?%", text)


def test_audit_save_disabled_without_choice_or_image_and_skip_works(audit_console):
    """Save stays disabled without a choice and without an image; Skip moves past a missing image."""
    env = audit_console
    page = env.page
    run_id = "run-skip"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    for image in env.images_root.iterdir():
        image.unlink()
    open_blind_audit(page, run_id)
    start_grading(page, "alice")

    page.get_by_text("The image is not available on this machine.").wait_for()
    save = page.get_by_role("button", name="Save grade")
    assert save.is_disabled()
    toggle(page, "No error")
    assert save.is_disabled()

    # Skip moves past each pair whose image is missing, and says so at the end.
    for _ in range(4):
        wait_for_pair_or_state(page)
        if "Grade them on a machine that has the images." in page.locator("body").inner_text():
            break
        page.get_by_role("button", name="Skip this pair").click()
    page.get_by_text("Grade them on a machine that has the images.", exact=False).wait_for()
    # Two pairs are in the sample, and a skip hides a whole pair, so the count names pairs.
    assert "You skipped 2 pairs. Grade them on a machine that has the images." in page.locator("body").inner_text()


def test_audit_try_again_reloads_a_failed_image(audit_console):
    """A failed image offers Try again; a retry that loads enables Save and the grade saves."""
    env = audit_console
    page = env.page
    run_id = "run-retry"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)

    # The first image request fails; a later one reaches the server.
    def fail_once(route):
        page.unroute("**/api/v1/audits/items/*/image", fail_once)
        route.abort()

    page.route("**/api/v1/audits/items/*/image", fail_once)
    start_grading(page, "alice")

    page.get_by_text("The image is not available on this machine.").wait_for()
    page.get_by_role("button", name="Try again").wait_for()
    page.get_by_role("button", name="Skip this pair").wait_for()
    assert page.get_by_role("button", name="Save grade").is_disabled()

    # Try again reloads the image; this time the request reaches the server.
    page.get_by_role("button", name="Try again").click()
    wait_for_image(page)
    page.locator("img[data-audit-image]").wait_for()
    assert "The image is not available on this machine." not in page.locator("body").inner_text()

    # With the image loaded, a choice enables Save and the grade saves.
    toggle(page, "Error")
    save = page.get_by_role("button", name="Save grade")
    assert save.is_enabled()
    before, _ = graded_count(page)
    save.click()
    wait_for_progress(page, before + 1)


def test_audit_409_shows_message_and_network_error_keeps_state(audit_console):
    """A 409 on save shows its message and offers the next pair; a network error keeps choice and note."""
    env = audit_console
    page = env.page
    run_id = "run-409"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)
    start_grading(page, "alice")
    wait_for_image(page)

    # Another grader saves the offered item first, through the API in the page context.
    assignment = page.evaluate(
        "async () => { const r = await fetch('http://127.0.0.1:8000/api/v1/audits/"
        + run_id
        + "/next?grader=alice'); return r.json(); }"
    )
    item_id = assignment["item"]["item_id"]
    status = page.evaluate(
        """async (itemId) => {
            const r = await fetch(`http://127.0.0.1:8000/api/v1/audits/items/${itemId}/grade`, {
                method: 'POST',
                headers: { 'content-type': 'application/json' },
                body: JSON.stringify({ grader: 'bob', has_error: true, note: null }),
            });
            return r.status;
        }""",
        arg=item_id,
    )
    assert status == 200

    # Saving the same item as alice conflicts: the message shows and the next pair is offered.
    toggle(page, "No error")
    page.get_by_role("button", name="Save grade").click()
    page.get_by_text("Saved grades are final", exact=False).wait_for()
    page.get_by_role("button", name="Load next pair").click()
    wait_for_pair_or_state(page)
    wait_for_image(page)

    # A network error on save keeps the selected grade and the note, and allows a retry.
    toggle(page, "Error")
    page.get_by_label("Note").fill("Keep this note")

    def fail_once(route):
        page.unroute("**/api/v1/audits/items/*/grade", fail_once)
        route.abort()

    page.route("**/api/v1/audits/items/*/grade", fail_once)
    page.get_by_role("button", name="Save grade").click()
    page.locator('[role="alert"]').first.wait_for()
    assert page.get_by_label("Note").input_value() == "Keep this note"
    assert page.locator('[data-act="au_error"]').get_attribute("aria-pressed") == "true"
    save = page.get_by_role("button", name="Save grade")
    assert save.is_enabled()
    before, _ = graded_count(page)
    save.click()
    wait_for_progress(page, before + 1)


def test_audit_page_and_bodies_never_name_a_pair_or_group(audit_console):
    """While grading, no page text, HTML or audit JSON body contains a pair ID, image ID or group."""
    env = audit_console
    page = env.page
    run_id = "run-blind"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    bodies = []

    def collect(response):
        if "/api/v1/audits" in response.url and "application/json" in response.headers.get("content-type", ""):
            bodies.append(response.text())

    page.on("response", collect)
    open_blind_audit(page, run_id)
    start_grading(page, "alice")
    save_grade(page, "No error")
    save_grade(page, "No error")

    for secret in AUDIT_SECRETS:
        assert secret not in page.locator("body").inner_text()
        assert secret not in page.locator("body").inner_html()
    assert bodies
    for body in bodies:
        for secret in AUDIT_SECRETS:
            assert secret not in body


def test_audit_idle_screen_makes_no_requests_and_save_stays_enabled(audit_console):
    """With a pair and its image on screen, idle time makes no requests; Error plus a note enables Save."""
    env = audit_console
    page = env.page
    run_id = "run-idle"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)
    start_grading(page, "alice")
    wait_for_image(page)

    counts = {"list": 0, "image": 0}

    def count(request) -> None:
        if "/api/v1/audits" not in request.url:
            return
        counts["image" if "/image" in request.url else "list"] += 1

    page.on("request", count)
    first = dict(counts)
    page.wait_for_timeout(2000)
    assert counts == first

    # Selecting Error enables Save grade, and typing a note keeps it enabled.
    toggle(page, "Error")
    save = page.get_by_role("button", name="Save grade")
    assert save.is_enabled()
    page.get_by_label("Note").fill("Typed while the screen idles")
    page.wait_for_timeout(500)
    assert save.is_enabled()
    assert page.locator('[data-act="au_error"]').get_attribute("aria-pressed") == "true"


def test_audit_leaving_and_returning_keeps_the_session(audit_console):
    """Leaving the screen during grading and coming back shows the pair again, without a page reload."""
    env = audit_console
    page = env.page
    run_id = "run-leave"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)
    start_grading(page, "alice")
    wait_for_image(page)

    page.get_by_role("link", name="Dashboard").click()
    page.get_by_role("link", name="Blind audit").click()
    wait_for_pair_or_state(page)
    wait_for_image(page)

    assert page.evaluate("performance.getEntriesByType('navigation').length") == 1
    page.get_by_text("Grading as alice", exact=False).wait_for()
    assert page.get_by_role("button", name="Save grade").count() == 1
    question = page.locator('p[lang="en"]').first.inner_text()
    assert question in {texts[0] for texts in AUDIT_ENGLISH.values()}


def test_audit_old_report_with_four_results_still_renders(audit_console):
    """A gate report saved before the audit results existed renders without an error."""
    env = audit_console
    page = env.page
    run_id = "run-old"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    directory = env.tmp_path / "data" / "api-runs" / "dry_run" / run_id / "gate-reports"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "gate_old.json").write_text(
        json.dumps(
            {
                "gate_run_id": "gate_old",
                "run_id": run_id,
                "batch_id": "batch-old",
                "created_at": "2025-01-01T00:00:00Z",
                "status": "ready_for_audit",
                "counts_by_status": {"pass": 4},
                "results": [
                    {
                        "gate_id": gate_id,
                        "numerator": 0,
                        "denominator": 4,
                        "passed": True,
                        "reason": None,
                        "findings": [],
                    }
                    for gate_id in (
                        "one_result_per_pair",
                        "same_english_source",
                        "checked_text_unchanged",
                        "no_incorrect_merges",
                    )
                ],
            }
        ),
        encoding="utf-8",
    )

    page.get_by_role("link", name="Batches").click()
    row = page.locator('tr[data-act="report_open"]', has_text=run_id)
    row.wait_for()
    row.click()
    page.get_by_text("Ready for audit", exact=True).first.wait_for()
    checks = page.locator('section.card:has-text("Deterministic checks") tbody tr')
    assert checks.count() == 4


def test_audit_screen_has_no_overflow_at_390px(audit_console):
    """The audit screen and the report fit a narrow phone window without horizontal scrolling."""
    env = audit_console
    page = env.page
    page.set_viewport_size({"width": 390, "height": 844})
    run_id = "run-narrow"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)
    start_grading(page, "alice")
    save_grade(page, "No error")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    run_gate_on_batches(page, run_id)
    page.get_by_text("Ready for audit", exact=True).first.wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_audit_all_grades_saved_after_skips_shows_open_batches(audit_console, review_database):
    """When every grade is saved, the screen says so and offers Open Batches, even after skips."""
    env = audit_console
    page = env.page
    run_id = "run-skipdone"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    for image in env.images_root.iterdir():
        image.unlink()
    open_blind_audit(page, run_id)
    start_grading(page, "alice")

    # Alice skips one pair whose image is missing; the next pair shows the same failure.
    page.get_by_text("The image is not available on this machine.").wait_for()
    page.get_by_role("button", name="Skip this pair").click()
    wait_for_pair_or_state(page)
    page.get_by_text("The image is not available on this machine.").wait_for()

    # Other graders finish every grade, including the skipped pair.
    grade_all_open(review_database, run_id)

    # Alice moves past the pair on screen: all grades are saved, so the skip message yields.
    page.get_by_role("button", name="Skip this pair").click()
    page.get_by_text("All grades are saved. Run the batch gate again to get the result.", exact=False).wait_for()
    page.get_by_role("button", name="Open Batches").wait_for()
    assert "You skipped" not in page.locator("body").inner_text()


def test_audit_name_field_follows_the_review_screen_name(audit_console):
    """A name set on the Review screen fills the audit name field without a page reload."""
    env = audit_console
    page = env.page
    verdict = make_audit_verdicts(env, "review-run")[0]
    review = ReviewItem(
        review_id=uuid4(),
        run_id="review-run",
        kind="qa_validation",
        target_ids=[verdict.pair_id],
        priority="P2",
        evidence=ReviewEvidence(pair=verdict),
    )
    app.state.reviews.repository.enqueue([review])

    # Open the review on the Review screen and set the name there.
    page.evaluate(f"() => {{ location.hash = '#/qa_validation?id={review.review_id}'; }}")
    field = page.get_by_label("Reviewer ID")
    field.wait_for()
    field.fill("carol")

    # The Blind audit screen takes the name over, without a reload of the page.
    page.get_by_role("link", name="Blind audit").click()
    name = page.get_by_label("Your name")
    name.wait_for()
    assert name.input_value() == "carol"
    assert page.evaluate("performance.getEntriesByType('navigation').length") == 1


def test_audit_refresh_retries_a_failed_pair_load(audit_console):
    """A 503 on next shows its message; Refresh loads the pair once the API works again."""
    env = audit_console
    page = env.page
    run_id = "run-503"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)

    def fail_once(route):
        page.unroute("**/api/v1/audits/*/next*", fail_once)
        route.fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps({"detail": "The audit database is not available."}),
        )

    page.route("**/api/v1/audits/*/next*", fail_once)
    page.get_by_label("Your name").fill("alice")
    page.get_by_role("button", name="Start grading").click()
    page.get_by_text("The audit database is not available.").first.wait_for()
    assert page.get_by_role("button", name="Save grade").count() == 0

    # Refresh loads the batches and the pair again; the second request reaches the API.
    page.get_by_role("button", name="Refresh").click()
    wait_for_pair_or_state(page)
    wait_for_image(page)
    assert page.get_by_role("button", name="Save grade").count() == 1
    assert "The audit database is not available." not in page.locator("body").inner_text()


def test_audit_redraw_keeps_the_note_caret(audit_console):
    """A redraw keeps the caret in the note: typed text lands where the cursor was."""
    env = audit_console
    page = env.page
    run_id = "run-caret"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    open_blind_audit(page, run_id)
    start_grading(page, "alice")
    wait_for_image(page)

    note = page.get_by_label("Note")
    note.click()
    page.keyboard.type("abcdef")
    assert note.input_value() == "abcdef"

    # Cursor in the middle, then a redraw: the next letter lands at the cursor, not at the end.
    page.evaluate(
        """() => {
            const field = document.querySelector('[data-input="au_note"]');
            field.focus();
            field.setSelectionRange(3, 3);
        }"""
    )
    page.evaluate("() => render()")
    assert note.input_value() == "abcdef"
    page.keyboard.type("X")
    assert note.input_value() == "abcXdef"

    # Cursor at the end, then a redraw: the next letter appends.
    page.evaluate(
        """() => {
            const field = document.querySelector('[data-input="au_note"]');
            field.focus();
            field.setSelectionRange(7, 7);
        }"""
    )
    page.evaluate("() => render()")
    page.keyboard.type("Y")
    assert note.input_value() == "abcXdefY"


def test_audit_open_button_needs_a_sample(audit_console):
    """Open blind audit shows only when an audit result carries a ceiling from a sample."""
    env = audit_console
    page = env.page

    # Without a sample: a ready_for_audit report whose audit results have no ceiling.
    other_id = "run-nosample"
    write_audit_run(env, other_id, make_audit_verdicts(env, other_id))
    directory = env.tmp_path / "data" / "api-runs" / "dry_run" / other_id / "gate-reports"
    directory.mkdir(parents=True, exist_ok=True)
    results = [
        {
            "gate_id": gate_id,
            "numerator": 0,
            "denominator": 4,
            "passed": True,
            "reason": None,
            "findings": [],
        }
        for gate_id in ("one_result_per_pair", "same_english_source", "checked_text_unchanged", "no_incorrect_merges")
    ] + [
        {
            "gate_id": gate_id,
            "numerator": None,
            "denominator": None,
            "passed": None,
            "reason": "Add the audit section to the pipeline YAML file.",
            "findings": [],
            "upper_bound": None,
            "ceiling": None,
        }
        for gate_id in ("error_rate_group_1", "error_rate_group_2")
    ]
    (directory / "gate_nosample.json").write_text(
        json.dumps(
            {
                "gate_run_id": "gate_nosample",
                "run_id": other_id,
                "batch_id": "batch-nosample",
                "created_at": "2025-01-02T00:00:00Z",
                "status": "ready_for_audit",
                "counts_by_status": {"pass": 4},
                "results": results,
            }
        ),
        encoding="utf-8",
    )

    # With a sample: the gate draws one, and the button shows.
    run_id = "run-sample"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    run_gate_on_batches(page, run_id)
    page.get_by_text("Ready for audit", exact=True).first.wait_for()
    assert page.get_by_role("button", name="Open blind audit").count() == 1

    page.get_by_role("link", name="Batches").click()
    row = page.locator('tr[data-act="report_open"]', has_text=other_id)
    row.wait_for()
    row.click()
    page.get_by_text("Ready for audit", exact=True).first.wait_for()
    assert page.get_by_role("button", name="Open blind audit").count() == 0


def test_audit_report_shows_notes_without_the_known_errors_message(audit_console, review_database):
    """A passed report lists No-error notes and does not call them known errors."""
    env = audit_console
    page = env.page
    run_id = "run-notes"
    write_audit_run(env, run_id, make_audit_verdicts(env, run_id))
    run_gate_on_batches(page, run_id)
    page.get_by_text("Ready for audit", exact=True).first.wait_for()

    with psycopg.connect(review_database) as connection:
        noted_pair = connection.execute(
            "SELECT pair_id FROM audit_items WHERE run_id = %s ORDER BY item_id LIMIT 1", (run_id,)
        ).fetchone()[0]
    grade_all_open(review_database, run_id, note_pair=noted_pair, note_text="The image does not match the question.")

    run_gate_on_batches(page, run_id)
    page.get_by_text("Passed", exact=True).first.wait_for()
    card = page.locator('section.card:has-text("Blind audit")')
    card.get_by_text("Notes on pairs without an error:").wait_for()
    text = card.inner_text()
    assert noted_pair in text
    assert "The image does not match the question." in text
    assert page.get_by_text("The batch passed with known errors", exact=False).count() == 0
