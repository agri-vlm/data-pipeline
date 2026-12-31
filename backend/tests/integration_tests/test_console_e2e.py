"""Drive the local console and API together with only the model provider replaced."""

import json
import os
import socket
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import httpx2
import pytest
import uvicorn
import yaml
from openai import NotFoundError
from openai.resources import AsyncModels
from openai.types import Model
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

                # A verdict changed after the run blocks the next gate run at check 7.1.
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


SETTINGS_MODELS = ["gpt-6-sol", "gpt-5.5", "gpt-6-luna"]
SETTINGS_ENV_KEY = "fake-env-key"
SETTINGS_ENTERED_KEY = "fake-entered-key"
SETTINGS_CONSOLE_URL = "http://127.0.0.1:5173"
SETTINGS_SCREEN_URL = SETTINGS_CONSOLE_URL + "/#/settings"
SETTINGS_YAML = "settings.yaml"
SETTINGS_API = "**/api/v1/settings/models"
ACTIVE_POLICY_SETTINGS = {
    "providers": [{"name": "openai", "base_url": None, "key_source": "environment"}],
    "roles": [
        {"role": "translation", "model": "openai:gpt-6-luna", "thinking": "low"},
        {"role": "judge_a", "model": "openai:gpt-5.5", "thinking": "low"},
    ],
    "prices": {},
    "override": "none",
    "active_policy_version": "locked",
}


def settings_config(tmp_path):
    """A YAML file with one provider, a translation model and one judge role."""
    return {
        "app": {"data_dir": str(tmp_path)},
        "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
        "models": {
            "translation": {"model": "openai:gpt-6-luna", "settings": {"thinking": "low"}},
            "judge_a": {"model": "openai:gpt-5.5", "settings": {"thinking": "low"}},
        },
        "glossary": {"path": "names.csv", "version": "v1"},
        "translation": {"source": "pairs.parquet", "policy_version": "draft", "prompt": "Translate."},
        "translation_rules": {"english_words": ["leaf"]},
        "validation": {"judge_roles": ["judge_a"], "policy_version": "draft", "judge_prompt": "Judge."},
    }


def fake_settings_provider(monkeypatch):
    """Replace only the provider: its model list and its model lookup."""

    async def list_models(self, **kwargs):
        models = [Model(id=name, object="model", created=0, owned_by="openai") for name in SETTINGS_MODELS]
        return SimpleNamespace(data=models)

    async def retrieve_model(self, model, **kwargs):
        if model not in SETTINGS_MODELS:
            request = httpx2.Request("GET", f"https://api.openai.com/v1/models/{model}")
            raise NotFoundError("The model does not exist", response=httpx2.Response(404, request=request), body=None)
        return Model(id=model, object="model", created=0, owned_by="openai")

    monkeypatch.setattr(AsyncModels, "list", list_models)
    monkeypatch.setattr(AsyncModels, "retrieve", retrieve_model)


@pytest.fixture
def settings_console(tmp_path, monkeypatch):
    """A console page with a Settings YAML, an environment key and a fake OpenAI provider."""
    playwright = pytest.importorskip("playwright.sync_api")
    path = tmp_path / SETTINGS_YAML
    path.write_text(yaml.safe_dump(settings_config(tmp_path)), encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr(SETTINGS_ENV_KEY))
    fake_settings_provider(monkeypatch)
    with playwright.sync_playwright() as driver, Console(driver, timeout=10000) as console:
        try:
            yield console
            assert not console.errors
        except Exception:
            print(console.errors, console.page.locator("body").inner_text()[-1600:])
            raise


def open_settings(page):
    """Open the Settings screen by its route and wait for its fields."""
    page.goto(SETTINGS_SCREEN_URL)
    page.get_by_label("Translation model").wait_for()


def open_settings_from_sidebar(page):
    """Open the Settings screen from the sidebar link, as a person does."""
    page.goto(SETTINGS_CONSOLE_URL + "/")
    page.get_by_role("link", name="Settings", exact=True).click()
    page.get_by_label("Translation model").wait_for()


def selected_text(select):
    return select.evaluate("el => el.selectedOptions[0]?.textContent.trim() ?? ''")


def settings_snapshot(page):
    """Every field of the screen, so a test can prove that a request changed none."""
    labels = (
        "Translation model",
        "Translation thinking",
        "Judge a model",
        "Judge a thinking",
        "Base URL",
        "API key",
    )
    values = {label: page.get_by_label(label).input_value() for label in labels}
    for role in ("Translation model", "Judge a model"):
        model = values[role]
        if model:
            values[f"Input price of {model}"] = page.get_by_label(f"Input price of {model}").input_value()
            values[f"Output price of {model}"] = page.get_by_label(f"Output price of {model}").input_value()
    return values


def test_settings_screen_saves_a_model_prices_and_a_key(settings_console):
    page = settings_console.page
    open_settings_from_sidebar(page)
    page.get_by_text("ENVIRONMENT", exact=True).wait_for()
    key_field = page.get_by_label("API key")
    assert key_field.get_attribute("type") == "password"

    page.get_by_label("Translation model").fill("openai:gpt-6-sol")
    page.get_by_label("Translation thinking").select_option(label="high")
    page.get_by_label("Input price of openai:gpt-6-sol").fill("1.5")
    page.get_by_label("Output price of openai:gpt-6-sol").fill("3.5")
    key_field.fill(SETTINGS_ENTERED_KEY)
    page.get_by_role("button", name="Save settings").click()

    page.get_by_text("Settings saved. New runs use them.").wait_for()
    assert page.get_by_label("API key").input_value() == ""
    page.get_by_text("SAVED", exact=True).wait_for()
    assert page.get_by_text("ENVIRONMENT", exact=True).count() == 0
    storage = page.evaluate(
        "() => JSON.stringify([...Object.entries(localStorage), ...Object.entries(sessionStorage)])"
    )
    assert SETTINGS_ENTERED_KEY not in storage
    assert SETTINGS_ENTERED_KEY not in page.content()

    page.reload()
    page.get_by_label("Translation model").wait_for()
    assert page.get_by_label("Translation model").input_value() == "openai:gpt-6-sol"
    assert selected_text(page.get_by_label("Translation thinking")) == "high"
    assert float(page.get_by_label("Input price of openai:gpt-6-sol").input_value()) == 1.5
    assert float(page.get_by_label("Output price of openai:gpt-6-sol").input_value()) == 3.5
    assert page.get_by_label("API key").input_value() == ""
    page.get_by_text("SAVED", exact=True).wait_for()


def test_settings_check_connection_lists_models_without_changing_fields(settings_console):
    page = settings_console.page
    open_settings(page)
    list_id = page.get_by_label("Translation model").get_attribute("list")
    assert list_id
    assert page.get_by_label("Judge a model").get_attribute("list") == list_id
    options = "(id) => [...document.getElementById(id).options].map(option => option.value)"
    assert page.evaluate(options, list_id) == []
    before = settings_snapshot(page)

    page.get_by_role("button", name="Check connection").click()
    page.get_by_text("The provider offers 3 models.").wait_for()

    assert sorted(page.evaluate(options, list_id)) == ["openai:gpt-5.5", "openai:gpt-6-luna", "openai:gpt-6-sol"]
    assert settings_snapshot(page) == before


def test_settings_refused_save_shows_the_detail_and_keeps_every_field(settings_console):
    page = settings_console.page
    open_settings(page)
    page.get_by_label("Translation thinking").select_option(label="Model default")
    page.get_by_label("Translation model").fill("openai:gpt-6-unknown")
    page.get_by_label("API key").fill(SETTINGS_ENTERED_KEY)
    before = settings_snapshot(page)

    page.get_by_role("button", name="Save settings").click()
    alert = page.get_by_role("alert")
    alert.get_by_text("models.translation: the provider does not know the model gpt-6-unknown").wait_for()
    assert settings_snapshot(page) == before
    assert page.get_by_label("API key").input_value() == SETTINGS_ENTERED_KEY


def test_settings_price_row_is_shared_by_roles_with_the_same_model(settings_console):
    page = settings_console.page
    open_settings(page)
    page.get_by_label("Judge a model").fill("openai:gpt-6-luna")
    page.get_by_label("Input price of openai:gpt-5.5").wait_for(state="hidden")
    assert page.get_by_label("Input price of openai:gpt-6-luna").count() == 1
    assert page.get_by_label("Output price of openai:gpt-6-luna").count() == 1

    page.get_by_label("Input price of openai:gpt-6-luna").fill("2")
    page.get_by_label("Output price of openai:gpt-6-luna").fill("4")
    page.get_by_label("Judge a model").fill("openai:gpt-6-sol")
    new_input = page.get_by_label("Input price of openai:gpt-6-sol")
    new_input.wait_for()
    assert new_input.input_value() == ""
    assert page.get_by_label("Output price of openai:gpt-6-sol").input_value() == ""
    assert page.get_by_label("Input price of openai:gpt-6-luna").input_value() == "2"
    assert page.get_by_label("Output price of openai:gpt-6-luna").input_value() == "4"


def test_settings_half_filled_price_blocks_the_save(settings_console):
    page = settings_console.page
    open_settings(page)
    page.get_by_label("Input price of openai:gpt-6-luna").fill("1")
    page.get_by_label("Output price of openai:gpt-6-luna").fill("")
    page.evaluate("""() => {
      window.__settingsRequests = [];
      const send = window.fetch;
      window.fetch = (url, options) => {
        window.__settingsRequests.push({ url: String(url), method: (options && options.method) || 'GET' });
        return send(url, options);
      };
    }""")

    save = page.get_by_role("button", name="Save settings")
    assert save.is_enabled()
    save.click()
    alert = page.get_by_role("alert")
    alert.get_by_text("Enter both prices of openai:gpt-6-luna, or leave both empty.").wait_for()
    sent = page.evaluate("() => window.__settingsRequests")
    saved = [request for request in sent if request["method"] == "PUT" and request["url"].endswith("/settings/models")]
    assert not saved
    assert float(page.get_by_label("Input price of openai:gpt-6-luna").input_value()) == 1
    assert page.get_by_label("Output price of openai:gpt-6-luna").input_value() == ""


def test_settings_typing_a_model_name_keeps_focus_and_caret(settings_console):
    page = settings_console.page
    open_settings(page)
    judge = page.get_by_label("Judge a model")
    judge.click()
    judge.fill("")
    typed = ""
    for char in "openai:gpt-6-sol":
        page.keyboard.type(char)
        typed += char
        assert judge.evaluate("el => el === document.activeElement")
        assert judge.evaluate("el => el.selectionStart === el.value.length && el.selectionEnd === el.value.length")
        assert judge.input_value() == typed
        assert page.get_by_label("Translation model").input_value() == "openai:gpt-6-luna"


def test_settings_active_policy_needs_a_confirmed_button(settings_console):
    page = settings_console.page
    page.route(SETTINGS_API, lambda route: route.fulfill(status=200, json=ACTIVE_POLICY_SETTINGS))
    open_settings(page)
    page.get_by_role("button", name="Save and turn production off").wait_for()
    page.get_by_label("Translation model").fill("openai:gpt-6-sol")

    with page.expect_request(lambda request: request.method == "PUT") as info:
        page.get_by_role("button", name="Save settings").click()
    assert info.value.post_data_json["confirm_policy_loss"] is False
    page.get_by_text("Settings saved. New runs use them.").wait_for()

    with page.expect_request(lambda request: request.method == "PUT") as info:
        page.get_by_role("button", name="Save and turn production off").click()
    assert info.value.post_data_json["confirm_policy_loss"] is True

    page.unroute(SETTINGS_API)
    page.reload()
    page.get_by_label("Translation model").wait_for()
    assert page.get_by_role("button", name="Save and turn production off").count() == 0
    assert page.get_by_role("button", name="Save settings").count() == 1


def test_settings_stale_override_explains_the_yaml_change(tmp_path, settings_console):
    page = settings_console.page
    open_settings(page)
    page.get_by_label("Translation model").fill("openai:gpt-6-sol")
    page.get_by_role("button", name="Save settings").click()
    page.get_by_text("Settings saved. New runs use them.").wait_for()
    assert page.get_by_label("Translation model").input_value() == "openai:gpt-6-sol"

    settings_console.stop_api()
    config_path = tmp_path / SETTINGS_YAML
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["models"]["translation"]["settings"]["thinking"] = "high"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    settings_console.start_api()

    page.reload()
    page.get_by_text(
        "The YAML file changed after the last save, so the saved models are not in use. Save to replace them."
    ).wait_for()
    page.get_by_label("Translation model").wait_for()
    assert page.get_by_label("Translation model").input_value() == "openai:gpt-6-luna"
    assert selected_text(page.get_by_label("Translation thinking")) == "high"


def test_settings_draft_survives_navigation_but_the_key_does_not(settings_console):
    page = settings_console.page
    open_settings(page)
    page.get_by_label("Translation model").fill("openai:gpt-6-sol")
    page.get_by_label("API key").fill(SETTINGS_ENTERED_KEY)

    page.get_by_role("link", name="Activity", exact=True).click()
    page.get_by_role("link", name="Settings", exact=True).click()
    page.get_by_label("Translation model").wait_for()
    assert page.get_by_label("Translation model").input_value() == "openai:gpt-6-sol"
    assert page.get_by_label("API key").input_value() == ""


def test_settings_fields_are_disabled_while_a_save_runs(settings_console):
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
    page.get_by_label("Translation model").fill("openai:gpt-6-sol")
    with page.expect_request(lambda request: request.method == "PUT"):
        page.get_by_role("button", name="Save settings").click()
    assert len(held) == 1

    fields = [
        page.get_by_label("Translation model"),
        page.get_by_label("Translation thinking"),
        page.get_by_label("Judge a model"),
        page.get_by_label("Judge a thinking"),
        page.get_by_label("Input price of openai:gpt-6-sol"),
        page.get_by_label("Output price of openai:gpt-6-sol"),
        page.get_by_label("Base URL"),
        page.get_by_label("API key"),
    ]
    for field in fields:
        expect(field).to_be_disabled()
    for name in ("Check connection", "Save settings"):
        expect(page.get_by_role("button", name=name)).to_be_disabled()

    body = held[0].request.post_data_json
    answer = {
        "providers": [{"name": "openai", "base_url": None, "key_source": "environment"}],
        "roles": body["roles"],
        "prices": body["prices"],
        "override": "active",
        "active_policy_version": None,
    }
    held[0].fulfill(status=200, json=answer)
    expect(page.get_by_label("Translation model")).to_be_enabled()
    expect(page.get_by_role("button", name="Save settings")).to_be_enabled()
    expect(page.get_by_label("Translation model")).to_have_value("openai:gpt-6-sol")
