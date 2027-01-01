"""Shared fake OpenAI provider and helpers for provider batch tests."""

import asyncio
import json
import threading
import time
from pathlib import Path

import duckdb
import httpx2
import pytest
import yaml
from pydantic import SecretStr

from src.app_config import app_config

RUNS_URL = "/api/v1/runs"
FAKE_KEY = "fake-test-key"
PAIR_COUNT = 3
TRANSLATION_MODEL = "openai:gpt-6-luna"
SHARED_JUDGE_MODEL = "openai:gpt-5.5"
OTHER_JUDGE_MODEL = "openai:gpt-6-sol"
TRANSLATION_MODEL_ID = "gpt-6-luna"
SHARED_JUDGE_MODEL_ID = "gpt-5.5"
OTHER_JUDGE_MODEL_ID = "gpt-6-sol"
JUDGE_ROLES = ["judge_a", "judge_b", "judge_c"]
PRICES = {
    TRANSLATION_MODEL: {"input_price": 1.0, "output_price": 2.0},
    SHARED_JUDGE_MODEL: {"input_price": 3.0, "output_price": 4.0},
    OTHER_JUDGE_MODEL: {"input_price": 5.0, "output_price": 6.0},
}


def pipeline_config(*, provider_batches: bool, poll_seconds: float = 0.01, price_ratio: float = 0.5) -> dict:
    """A YAML with three judge roles, two of them on one model, and prices for every model."""
    config = {
        "app": {"data_dir": "."},
        "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
        "models": {
            "translation": {"model": TRANSLATION_MODEL, "settings": {"thinking": "low"}},
            "judge_a": {"model": SHARED_JUDGE_MODEL, "settings": {"thinking": "low"}},
            "judge_b": {"model": SHARED_JUDGE_MODEL, "settings": {"thinking": "low"}},
            "judge_c": {"model": OTHER_JUDGE_MODEL, "settings": {"thinking": "low"}},
        },
        "prices": PRICES,
        "glossary": {"path": "names.csv", "version": "v1"},
        "translation": {"source": "pairs.parquet", "policy_version": "locked", "prompt": "Translate."},
        "translation_rules": {"english_words": ["leaf"]},
        "validation": {
            "judge_roles": JUDGE_ROLES,
            "policy_version": "locked",
            "judge_prompt": "Judge.",
        },
    }
    if provider_batches:
        config["provider_batches"] = {"price_ratio": price_ratio, "poll_seconds": poll_seconds}
    return config


def write_pipeline(tmp_path, monkeypatch, config: dict):
    """Write the YAML, the glossary and three pairs in one image group; two pairs are equal."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    (tmp_path / "names.csv").write_text("source,target\ntea,chè\n", encoding="utf-8")
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT id AS qa_id, 'image' AS image_id, 'leaf' AS split_group_id, 'val' AS split,
                   'diagnosis' AS question_category, question, answer,
                   'tea' AS crop, 'red leaf spot' AS disease, 'disease' AS category, 'UNKNOWN' AS severity
            FROM (VALUES
                ('a', 'What a', 'Red leaf spot'),
                ('b', 'What a', 'Red leaf spot'),
                ('c', 'What c', 'Red leaf spot')
            ) pairs(id, question, answer)
        """).write_parquet(str(tmp_path / "pairs.parquet"))
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr(FAKE_KEY))
    return config_path


def start_run(client, tmp_path, run_id: str, *, delivery: str | None, auto_repair: bool = False):
    """Import the pairs, select all of them and start a dry run, with a delivery only when given."""
    imported = client.post(
        "/api/v1/datasets/import",
        content=(tmp_path / "pairs.parquet").read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert imported.status_code == 200, imported.text
    selection = client.post(
        "/api/v1/selections",
        json={"dataset_id": imported.json()["dataset_id"], "sample_size": PAIR_COUNT, "seed": 1, "method": "all"},
    )
    assert selection.status_code == 200, selection.text
    body = {
        "run_id": run_id,
        "selection_id": selection.json()["selection_id"],
        "mode": "dry_run",
        "processing_size": PAIR_COUNT,
        "auto_repair": auto_repair,
    }
    if delivery is not None:
        body["delivery"] = delivery
    return client.post(RUNS_URL, json=body)


def resume_run(client, run_id: str):
    return client.post(f"{RUNS_URL}/{run_id}/resume")


def cancel_run(client, run_id: str):
    return client.post(f"{RUNS_URL}/{run_id}/cancel")


def wait_for_run(client, run_id: str, timeout: float = 5) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        summary = client.get(f"{RUNS_URL}/{run_id}").json()
        if summary["status"] != "running":
            return summary
        time.sleep(0.01)
    pytest.fail(f"Run {run_id} did not finish")


def wait_for_condition(predicate, timeout: float = 5, message: str = "Condition not met"):
    """Poll until the predicate returns true, or fail."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail(message)


def run_folder(tmp_path, run_id: str, mode: str = "dry_run") -> Path:
    """The folder of one run under the data directory."""
    return tmp_path / "api-runs" / mode / run_id


def error_response(request: httpx2.Request, status_code: int, message: str) -> httpx2.Response:
    error = {"message": message, "type": "invalid_request_error"}
    return httpx2.Response(status_code, json={"error": error}, request=request)


def multipart_field(content: bytes, content_type: str, name: str) -> bytes:
    """Return the bytes of one text or file field of a multipart/form-data request."""
    boundary = content_type.split("boundary=", 1)[1].strip().strip('"')
    delimiter = b"--" + boundary.encode()
    for part in content.split(delimiter)[1:]:
        header_block, separator, body = part.partition(b"\r\n\r\n")
        if not separator or f'name="{name}"'.encode() not in header_block:
            continue
        return body.removesuffix(b"\r\n")
    raise AssertionError(f"No multipart field named {name!r}")


def batch_errors(lines: list[dict]) -> list[dict]:
    """The provider errors of a batch input file with a duplicate custom_id or more than one model."""
    errors = []
    seen = set()
    for number, line in enumerate(lines, start=1):
        if line["custom_id"] in seen:
            errors.append(
                {"code": "invalid_request", "message": f"Duplicate custom_id: {line['custom_id']}", "line": number}
            )
        seen.add(line["custom_id"])
    models = sorted({line["body"]["model"] for line in lines})
    if len(models) > 1:
        errors.append(
            {
                "code": "invalid_request",
                "message": f"A batch must use one model, got: {', '.join(models)}",
                "line": None,
            }
        )
    return errors


class FakeProvider:
    """Fake OpenAI API at the HTTP boundary, with files and batches kept in memory."""

    def __init__(self):
        self.requests: list[dict] = []
        self.files: dict[str, dict] = {}
        self.batches: dict[str, dict] = {}
        self.live = False
        self.hold = False
        self.fail_file_upload_status: int | None = None
        self.hold_create: threading.Event | None = None
        self.create_arrived = threading.Event()
        self.hold_cancel: threading.Event | None = None
        self.cancel_arrived = threading.Event()
        self.fail_cancel_status: int | None = None
        self.fail_status_check = False
        self.request_error_statuses: dict[str, int] = {}
        self.request_error_codes: dict[str, str] = {}
        self.judge_error_statuses: dict[str, int] = {}
        self.expired_matches: list[str] = []
        self.invalid_output = False
        self.judge_fail_corrections: dict[str, str] = {}
        self.translation_output_overrides: dict[str, dict] = {}
        self.response_model_override: str | None = None
        self._counter = 0

    def next_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}-{self._counter}"

    def requests_to(self, path: str) -> list[dict]:
        return [request for request in self.requests if request["path"] == path]

    def batch_lines(self, model: str) -> list[tuple[str, dict]]:
        """Every input line of a provider batch that uses `model`, with its batch ID."""
        return [
            (batch_id, line)
            for batch_id, batch in self.batches.items()
            for line in batch["lines"]
            if line["body"].get("model") == model
        ]

    def release(self) -> None:
        """Let every held provider batch end as completed."""
        for batch in self.batches.values():
            if batch["status"] == "in_progress":
                batch["status"] = "completed"

    def complete_model_batches(self, model_id: str) -> None:
        """Mark every in-progress batch that uses `model_id` as completed."""
        for batch in self.batches.values():
            if batch["status"] == "in_progress" and any(
                line["body"].get("model") == model_id for line in batch["lines"]
            ):
                batch["status"] = "completed"

    def _match_status(self, body: dict) -> int | None:
        """The HTTP status override for a request body, or None."""
        body_json = json.dumps(body)
        for match, status in self.request_error_statuses.items():
            if match in body_json:
                return status
        return None

    def _is_expired(self, body: dict) -> bool:
        body_json = json.dumps(body)
        return any(match in body_json for match in self.expired_matches)

    def _response_body(self, body: dict) -> dict:
        """The Responses API body for a translation request, or a vote for a judge request."""
        body_json = json.dumps(body)
        is_judge = '"vote"' in json.dumps(body["tools"])
        output = {"question_vietnamese": "Bệnh gì?", "answer_vietnamese": "Đốm lá đỏ"}
        if is_judge:
            for question, correction in self.judge_fail_corrections.items():
                if question in body_json:
                    output = {"vote": "fail", "reason": f"Wrong: {correction}", "correction": correction}
                    break
            else:
                output = {"vote": "pass", "reason": "Correct"}
        else:
            for match, override in self.translation_output_overrides.items():
                if match in body_json:
                    output = override
                    break
            if self.invalid_output:
                output = {"unexpected_field": "bad"}
        call = {
            "id": "fc_1",
            "type": "function_call",
            "call_id": "call_1",
            "name": body["tools"][0]["name"],
            "arguments": json.dumps(output, ensure_ascii=False),
            "status": "completed",
        }
        return {
            "id": "resp_1",
            "object": "response",
            "created_at": 0,
            "model": self.response_model_override or body["model"],
            "status": "completed",
            "output": [call],
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 100,
                "total_tokens": 1100,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        }

    def _output_line(self, batch_id: str, line: dict) -> str:
        """One line of the batch output file for an input line."""
        custom_id = line["custom_id"]
        body = line["body"]
        body_json = json.dumps(body)
        is_judge = '"vote"' in json.dumps(body.get("tools", []))
        status = self._match_status(body)
        if is_judge:
            for match, judge_status in self.judge_error_statuses.items():
                if match in body_json:
                    status = judge_status
                    break
        if status is not None:
            error: dict = {"message": f"HTTP {status}", "type": "invalid_request_error"}
            for match, code in self.request_error_codes.items():
                if match in body_json:
                    error["code"] = code
                    break
            return json.dumps(
                {
                    "id": f"batch_req_{batch_id}_{custom_id}",
                    "custom_id": custom_id,
                    "response": {
                        "status_code": status,
                        "request_id": "req_1",
                        "body": {"error": error},
                    },
                    "error": None,
                }
            )
        if self._is_expired(body):
            return json.dumps(
                {
                    "id": f"batch_req_{batch_id}_{custom_id}",
                    "custom_id": custom_id,
                    "response": None,
                    "error": {"code": "batch_expired", "message": "The request expired"},
                }
            )
        return json.dumps(
            {
                "id": f"batch_req_{batch_id}_{custom_id}",
                "custom_id": custom_id,
                "response": {
                    "status_code": 200,
                    "request_id": "req_1",
                    "body": self._response_body(body),
                },
                "error": None,
            }
        )

    async def handle(self, transport, request: httpx2.Request):
        content = await request.aread()
        content_type = request.headers.get("content-type", "")
        body = json.loads(content) if content and content_type.startswith("application/json") else None
        self.requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "url": str(request.url),
                "body": body,
                "content": content,
                "headers": request.headers,
            }
        )
        method, path = request.method, request.url.path
        if method == "POST" and path == "/v1/files":
            return self._upload_file(request, content, content_type)
        if method == "POST" and path == "/v1/batches":
            if self.hold_create is not None:
                self.create_arrived.set()
                await asyncio.to_thread(self.hold_create.wait, 10)
            return self._create_batch(request, body)
        if method == "GET" and path.startswith("/v1/batches/"):
            if self.fail_status_check:
                raise httpx2.ConnectError("Connection refused", request=request)
            return self._retrieve_batch(request, path.removeprefix("/v1/batches/"))
        if method == "POST" and path.startswith("/v1/batches/") and path.endswith("/cancel"):
            if self.hold_cancel is not None:
                self.cancel_arrived.set()
                await asyncio.to_thread(self.hold_cancel.wait, 10)
            return self._cancel_batch(request, path.removeprefix("/v1/batches/").removesuffix("/cancel"))
        if method == "GET" and path.startswith("/v1/files/") and path.endswith("/content"):
            return self._file_content(request, path.removeprefix("/v1/files/").removesuffix("/content"))
        if method == "DELETE" and path.startswith("/v1/files/"):
            return self._delete_file(request, path.removeprefix("/v1/files/"))
        if method == "POST" and path == "/v1/responses":
            return self._live_response(request, body)
        raise AssertionError(f"Unexpected provider request: {method} {request.url}")

    def _upload_file(self, request, content: bytes, content_type: str):
        if self.fail_file_upload_status is not None:
            return error_response(request, self.fail_file_upload_status, "The file upload failed")
        file_id = self.next_id("file")
        self.files[file_id] = {
            "id": file_id,
            "content": multipart_field(content, content_type, "file"),
            "filename": "batch.jsonl",
            "purpose": "batch",
        }
        return httpx2.Response(200, json=self._file_json(self.files[file_id]), request=request)

    @staticmethod
    def _file_json(file: dict) -> dict:
        return {
            "id": file["id"],
            "object": "file",
            "bytes": len(file["content"]),
            "created_at": 0,
            "filename": file["filename"],
            "purpose": file["purpose"],
            "status": "uploaded",
        }

    def _create_batch(self, request, body: dict):
        input_file_id = body["input_file_id"]
        lines = [
            json.loads(line)
            for line in self.files[input_file_id]["content"].decode("utf-8").splitlines()
            if line.strip()
        ]
        batch_id = self.next_id("batch")
        errors = batch_errors(lines)
        if errors:
            batch = {
                "id": batch_id,
                "input_file_id": input_file_id,
                "output_file_id": None,
                "status": "failed",
                "endpoint": body.get("endpoint", "/v1/responses"),
                "completion_window": body.get("completion_window", "24h"),
                "lines": lines,
                "errors": errors,
                "request_counts": {"total": len(lines), "completed": 0, "failed": len(lines)},
            }
        else:
            output_lines = [self._output_line(batch_id, line) for line in lines]
            output_file_id = self.next_id("file")
            self.files[output_file_id] = {
                "id": output_file_id,
                "content": "\n".join(output_lines).encode("utf-8"),
                "filename": "batch_output.jsonl",
                "purpose": "batch_output",
            }
            batch = {
                "id": batch_id,
                "input_file_id": input_file_id,
                "output_file_id": output_file_id,
                "status": "in_progress" if self.hold else "completed",
                "endpoint": body.get("endpoint", "/v1/responses"),
                "completion_window": body.get("completion_window", "24h"),
                "lines": lines,
                "errors": None,
                "request_counts": {"total": len(lines), "completed": len(lines), "failed": 0},
            }
        self.batches[batch_id] = batch
        return httpx2.Response(200, json=self._batch_json(batch), request=request)

    @staticmethod
    def _batch_json(batch: dict) -> dict:
        payload = {
            "id": batch["id"],
            "object": "batch",
            "endpoint": batch["endpoint"],
            "input_file_id": batch["input_file_id"],
            "completion_window": batch["completion_window"],
            "status": batch["status"],
            "created_at": 0,
            "request_counts": batch["request_counts"],
        }
        if batch["status"] == "completed" and batch["output_file_id"]:
            payload["output_file_id"] = batch["output_file_id"]
        if batch["status"] == "failed":
            payload["errors"] = {"object": "list", "data": batch["errors"]}
        if batch["status"] == "cancelled":
            payload["cancelled_at"] = 0
        return payload

    def _retrieve_batch(self, request, batch_id: str):
        batch = self.batches.get(batch_id)
        if batch is None:
            return error_response(request, 404, "Batch not found")
        return httpx2.Response(200, json=self._batch_json(batch), request=request)

    def _cancel_batch(self, request, batch_id: str):
        if self.fail_cancel_status is not None:
            return error_response(request, self.fail_cancel_status, "The cancel failed")
        batch = self.batches.get(batch_id)
        if batch is None:
            return error_response(request, 404, "Batch not found")
        if batch["status"] in ("in_progress", "canceling"):
            batch["status"] = "cancelled"
            return httpx2.Response(200, json=self._batch_json(batch), request=request)
        return error_response(request, 409, "Batch already ended")

    def _file_content(self, request, file_id: str):
        file = self.files.get(file_id)
        if file is None:
            return error_response(request, 404, "File not found")
        return httpx2.Response(200, content=file["content"], request=request)

    def _delete_file(self, request, file_id: str):
        self.files.pop(file_id, None)
        return httpx2.Response(200, json={"id": file_id, "object": "file", "deleted": True}, request=request)

    def _live_response(self, request, body: dict):
        if not self.live:
            return error_response(request, 500, "Live requests are not allowed in this test")
        return httpx2.Response(200, json=self._response_body(body), request=request)
