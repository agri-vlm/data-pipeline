"""Unit tests for the independent multi-judge validation panel."""

import asyncio
import json

import pytest
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from src.translation.schema import TranslatedPair
from src.validation.judges import JudgePanel, JudgeVote
from src.validation.rules import TranslationRule
from src.validation.schema import PersistedRuleFlag


def make_pair(**overrides) -> TranslatedPair:
    base = {
        "pair_id": "p1",
        "image_id": "img1",
        "image_reference": "img1.jpg",
        "group_id": "g1",
        "split": "train",
        "question_type": "diagnosis",
        "question_english": "What disease affects this tea leaf?",
        "answer_english": "Powdery mildew.",
        "answer_type": "open",
        "labels": {"crop": "tea", "disease": "powdery mildew", "category": "disease", "severity": "UNKNOWN"},
        "question_vietnamese": "Bệnh gì ảnh hưởng đến lá chè này?",
        "answer_vietnamese": "Bệnh phấn trắng.",
        "run_id": "run1",
        "batch_id": "batch1",
        "attempt": 1,
    }
    return TranslatedPair.model_validate(base | overrides)


def _reply(output: dict[str, object], *, delay: float = 0.0, seen: list[dict[str, object]] | None = None):
    async def respond(messages, info):
        payload = json.loads(messages[0].parts[-1].content)
        if seen is not None:
            seen.append(payload)
        if delay:
            await asyncio.sleep(delay)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)])

    return FunctionModel(respond, model_name="fake-judge")


def test_empty_judge_mapping_is_rejected():
    with pytest.raises(ValueError, match="at least one judge"):
        JudgePanel({}, "Judge the translation.")


def test_judges_run_in_parallel_receive_identical_payloads_and_keep_role_order():
    seen: dict[str, dict[str, object]] = {}

    def make_model(role: str, delay: float, output: dict[str, object]) -> FunctionModel:
        async def respond(messages, info):
            seen[role] = json.loads(messages[0].parts[-1].content)
            await asyncio.sleep(delay)
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)])

        return FunctionModel(respond, model_name=f"model-{role}")

    panel = JudgePanel(
        {
            "judge_a": make_model("judge_a", 0.05, {"vote": "pass", "reason": "Accurate."}),
            "judge_b": make_model(
                "judge_b", 0.01, {"vote": "fail", "reason": "Awkward wording.", "correction": "Lá chè này bị bệnh gì?"}
            ),
            "judge_c": make_model("judge_c", 0.0, {"vote": "pass", "reason": "Clear."}),
        },
        "Judge strictly.",
    )
    glossary = {"tea": "chè", "powdery mildew": "phấn trắng", "downy mildew": "sương mai"}
    warnings = [
        PersistedRuleFlag(
            rule=TranslationRule.ADDED_LABEL, details=("phấn trắng",), severity="warning", field="question"
        )
    ]

    votes = asyncio.run(panel.evaluate(make_pair(), glossary=glossary, warning_flags=warnings))

    assert [vote.role for vote in votes] == ["judge_a", "judge_b", "judge_c"]
    assert votes[0] == JudgeVote(role="judge_a", model="model-judge_a", status="valid", vote="pass", reason="Accurate.")
    assert votes[1] == JudgeVote(
        role="judge_b",
        model="model-judge_b",
        status="valid",
        vote="fail",
        reason="Awkward wording.",
        correction="Lá chè này bị bệnh gì?",
    )
    assert votes[2] == JudgeVote(role="judge_c", model="model-judge_c", status="valid", vote="pass", reason="Clear.")
    expected_payload = {
        "question_english": "What disease affects this tea leaf?",
        "answer_english": "Powdery mildew.",
        "question_vietnamese": "Bệnh gì ảnh hưởng đến lá chè này?",
        "answer_vietnamese": "Bệnh phấn trắng.",
        "question_type": "diagnosis",
        "question_glossary": {"tea": "chè"},
        "answer_glossary": {"powdery mildew": "phấn trắng"},
        "warnings": [{"rule": "added_label", "field": "question", "details": ["phấn trắng"]}],
    }
    assert seen == {"judge_a": expected_payload, "judge_b": expected_payload, "judge_c": expected_payload}


def test_payload_omits_empty_glossary_and_warnings():
    seen: list[dict[str, object]] = []
    panel = JudgePanel({"judge_a": _reply({"vote": "pass", "reason": "OK"}, seen=seen)}, "Judge.")

    asyncio.run(panel.evaluate(make_pair()))

    assert seen == [
        {
            "question_english": "What disease affects this tea leaf?",
            "answer_english": "Powdery mildew.",
            "question_vietnamese": "Bệnh gì ảnh hưởng đến lá chè này?",
            "answer_vietnamese": "Bệnh phấn trắng.",
            "question_type": "diagnosis",
        }
    ]


def test_invalid_and_error_judges_do_not_drop_other_votes():
    def invalid_output(_messages, _info):
        raise UnexpectedModelBehavior("Malformed output")

    def api_failure(_messages, _info):
        raise ModelAPIError(model_name="broken-judge", message="Rate limited")

    def runtime_failure(_messages, _info):
        raise RuntimeError("Socket reset")

    panel = JudgePanel(
        {
            "good": _reply({"vote": "pass", "reason": "Natural."}),
            "bad_output": FunctionModel(invalid_output, model_name="invalid-judge"),
            "api_error": FunctionModel(api_failure, model_name="broken-judge"),
            "other_error": FunctionModel(runtime_failure, model_name="reset-judge"),
        },
        "Judge.",
    )

    votes = asyncio.run(panel.evaluate(make_pair()))

    assert [vote.status for vote in votes] == ["valid", "invalid", "error", "error"]
    assert votes[0].vote == "pass"
    assert votes[1].role == "bad_output"
    assert votes[1].model == "invalid-judge"
    assert "Malformed output" in (votes[1].error or "")
    assert votes[2].role == "api_error"
    assert votes[2].model == "broken-judge"
    assert "Rate limited" in (votes[2].error or "")
    assert votes[3].role == "other_error"
    assert votes[3].model == "reset-judge"
    assert "Socket reset" in (votes[3].error or "")


def test_blank_correction_normalizes_to_none_and_persisted_warning_flags_serialize():
    seen: list[dict[str, object]] = []
    panel = JudgePanel(
        {"judge_a": _reply({"vote": "pass", "reason": "Accurate.", "correction": "   "}, seen=seen)},
        "Judge.",
    )
    warnings = [PersistedRuleFlag(rule="added_label", details=("bầu",), severity="warning", field="answer")]

    votes = asyncio.run(panel.evaluate(make_pair(), warning_flags=warnings))

    assert votes == [JudgeVote(role="judge_a", model="fake-judge", status="valid", vote="pass", reason="Accurate.")]
    assert seen[0]["warnings"] == [{"rule": "added_label", "field": "answer", "details": ["bầu"]}]
