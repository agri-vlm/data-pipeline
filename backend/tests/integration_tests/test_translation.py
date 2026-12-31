"""Translation from joined English Parquet through a local structured model."""

import json

import duckdb
import pytest
import yaml
from conftest import interrupt_policy_write
from fastapi.testclient import TestClient
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from src.app_config import app_config
from src.main import app


@pytest.fixture
def translation(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    config.write_text(
        yaml.safe_dump(
            {
                "app": {"data_dir": "."},
                "glossary": {"path": "names.csv", "version": "v1"},
                "translation": {
                    "source": str(tmp_path / "pairs.parquet"),
                    "policy_version": "locked",
                    "prompt": "Translate.",
                },
            }
        )
    )
    (tmp_path / "names.csv").write_text("source,target\ntea,chè\nred leaf spot,đốm lá đỏ\n")
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT id AS qa_id, 'image' AS image_id, 'leaf' AS split_group_id, 'val' AS split,
                   'diagnosis' AS question_category, question, answer,
                   'tea' AS crop, 'red leaf spot' AS disease, 'disease' AS category, 'UNKNOWN' AS severity
            FROM (VALUES
                ('a', 'What a', 'Red leaf spot'),
                ('b', 'What b', 'Red leaf spot'),
                ('mildew', 'Downy mildew?', 'Powdery mildew, not downy mildew.'),
                ('unknown', 'What?', 'Unknown')
            ) pairs(id, question, answer)
        """).write_parquet(str(tmp_path / "pairs.parquet"))
    calls = []

    def respond(messages, info):
        calls.append(json.loads(messages[0].parts[-1].content))
        if len(calls) == 2 and (tmp_path / "interrupt").exists():
            raise UnexpectedModelBehavior("No reply")
        output = {"question_vietnamese": "Bệnh gì?", "answer_vietnamese": "Đốm lá đỏ"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)])

    monkeypatch.setattr("src.pipeline.runtime.build_models", lambda *_: {"translation": FunctionModel(respond)})
    with TestClient(app) as client:
        yield client, calls


URL = "/api/v1/translation"
BATCH = {"run_id": "run1", "batch_id": "pilot", "pair_ids": ["a", "b"]}


def test_translate_resume_and_repair(translation, tmp_path):
    client, calls = translation
    response = client.post(URL, json=BATCH)
    assert response.status_code == 200, response.text
    first, second = response.json()
    assert first["split"] == "validation"
    assert first["group_id"] == "leaf"
    assert first["image_reference"] == "image"
    assert first["attempt"] == 1
    assert "translation_flags" not in first
    assert [call["question_english"] for call in calls] == ["What a", "What b"]
    assert calls[0] == {
        "question_english": "What a",
        "answer_english": "Red leaf spot",
        "answer_glossary": {"red leaf spot": "đốm lá đỏ"},
    }
    assert client.post(URL, json=BATCH).json() == [first, second]
    assert len(calls) == 2
    repair = dict(BATCH, pair_ids=["a"], repair_feedback="Correct the name")
    repaired = client.post(URL, json=repair).json()
    assert repaired == [dict(first, attempt=2, repair_feedback="Correct the name")]
    assert calls[-1]["repair_feedback"] == "Correct the name"
    assert calls[-1]["previous_translation"]["question_vietnamese"] == "Bệnh gì?"
    assert client.post(URL, json=repair).json() == repaired
    assert client.post(URL, json=dict(repair, repair_feedback="Different")).status_code == 409
    assert len(calls) == 3
    rows = (tmp_path / "runs/run1/translations.jsonl").read_text().splitlines()
    assert [json.loads(row)["attempt"] for row in rows] == [1, 1, 2]


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"pair_ids": ["a", "missing"]}, 422),
        ({"pair_ids": ["a", "a"]}, 422),
        ({"run_id": "../x"}, 422),
        ({"pair_ids": ["a"], "repair_feedback": "Fix this"}, 409),
    ],
)
def test_invalid_request_makes_no_calls(translation, changes, status):
    client, calls = translation
    assert client.post(URL, json=BATCH | changes).status_code == status
    assert not calls


def test_empty_glossary_stops_before_inference(translation, tmp_path):
    client, calls = translation
    (tmp_path / "names.csv").write_text("source,target\n")
    assert client.post(URL, json=BATCH).status_code == 422
    assert not calls


def test_resume_after_second_call_fails(translation, tmp_path):
    client, calls = translation
    (tmp_path / "interrupt").touch()
    assert client.post(URL, json=BATCH).status_code == 502
    assert client.post(URL, json=BATCH).status_code == 200
    assert [call["question_english"] for call in calls] == ["What a", "What b", "What b"]


def test_run_rejects_changed_glossary_and_group_reassignment(translation, tmp_path):
    client, calls = translation
    assert client.post(URL, json=dict(BATCH, pair_ids=["a"])).status_code == 200
    assert client.post(URL, json=dict(BATCH, pair_ids=["b"], batch_id="other")).status_code == 409
    (tmp_path / "names.csv").write_text("source,target\ntea,trà\nred leaf spot,đốm lá đỏ\n")
    assert client.post(URL, json=BATCH).status_code == 409
    assert len(calls) == 1


def test_unconfigured_model_disables_translation():
    with TestClient(app) as client:
        assert client.post(URL, json=BATCH).status_code == 503


def test_glossary_is_relative_to_config_and_matches_both_sides_of_a_comparison(translation, tmp_path):
    client, calls = translation
    (tmp_path / "names.csv").write_text(
        "source,target\nDowny mildew,sương mai\nPowdery mildew,phấn trắng\ntea,chè\n", encoding="utf-8"
    )
    response = client.post(URL, json=dict(BATCH, pair_ids=["mildew"]))
    assert response.status_code == 200
    payload = calls[0]
    assert payload["question_glossary"] == {"downy mildew": "sương mai"}
    assert payload["answer_glossary"] == {"powdery mildew": "phấn trắng", "downy mildew": "sương mai"}


def test_unmatched_text_has_no_glossary_fields(translation, tmp_path):
    client, calls = translation
    (tmp_path / "names.csv").write_text("source,target\ntea,chè\n", encoding="utf-8")
    response = client.post(URL, json=dict(BATCH, pair_ids=["unknown"]))
    assert response.status_code == 200
    assert calls == [{"question_english": "What?", "answer_english": "Unknown"}]


def test_glossary_can_contain_only_non_label_terms(translation, tmp_path):
    client, calls = translation
    (tmp_path / "names.csv").write_text("source,target\nleaf,lá\n", encoding="utf-8")
    response = client.post(URL, json=BATCH)
    assert response.status_code == 200
    assert calls[0]["answer_glossary"] == {"leaf": "lá"}
    assert "question_glossary" not in calls[0]
    assert response.json()[0]["labels"]["crop"] == "tea"


@pytest.mark.parametrize("request_body", [BATCH, dict(BATCH, pair_ids=["a"], repair_feedback="Fix the name")])
def test_missing_policy_blocks_resume_and_repair(translation, tmp_path, request_body):
    client, calls = translation
    assert client.post(URL, json=dict(BATCH, pair_ids=["a"])).status_code == 200
    directory = tmp_path / "runs/run1"
    artifact = directory / "translations.jsonl"
    original = artifact.read_bytes()
    policy = directory / "translation-policy.json"
    policy.unlink()

    response = client.post(URL, json=request_body)

    assert response.status_code == 409
    assert response.json()["detail"] == "Missing policy for existing translations. Start a new run."
    assert not policy.exists()
    assert artifact.read_bytes() == original
    assert len(calls) == 1


def test_translation_recovers_when_the_policy_write_stops_midway(translation, tmp_path):
    client, _ = translation
    run_dir = tmp_path / "runs" / "run1"
    policy_path = run_dir / "translation-policy.json"

    with interrupt_policy_write(run_dir, "translation"):
        with pytest.raises(OSError):
            client.post(URL, json=BATCH)
    assert not policy_path.exists()

    response = client.post(URL, json=BATCH)
    assert response.status_code == 200, response.text
    assert len(response.json()) == 2
    assert json.loads(policy_path.read_text(encoding="utf-8"))["policy_version"] == "locked"
