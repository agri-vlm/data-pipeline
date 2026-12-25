"""Independent multi-judge evaluation (step 5.2) for translated QA pairs."""

import asyncio
import json
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.run import AgentRunResult

from src.translation.glossary import mentions_term
from src.translation.schema import TranslatedPair
from src.validation.rules import RuleFlag
from src.validation.schema import JudgeVote, PersistedRuleFlag, Text


class JudgeOutput(BaseModel):
    """Structured verdict returned by one judge model."""

    model_config = ConfigDict(extra="forbid")

    vote: Literal["pass", "fail"]
    reason: Text
    correction: Text | None = None

    @field_validator("correction", mode="before")
    @classmethod
    def _normalize_blank_correction(cls, value: object) -> object:
        # OpenAI structured outputs often emit "" instead of null for optional string fields.
        if isinstance(value, str) and not value.strip():
            return None
        return value


class JudgePanel:
    """Runs independent judge agents in parallel against identical payloads."""

    def __init__(self, judges: Mapping[str, Model], prompt: str) -> None:
        if not judges:
            raise ValueError("JudgePanel requires at least one judge")
        self._agents: dict[str, tuple[str, Agent[None, JudgeOutput]]] = {
            role: (model.model_name, Agent(model, instructions=prompt, output_type=JudgeOutput, retries=0))
            for role, model in judges.items()
        }

    async def evaluate(
        self,
        pair: TranslatedPair,
        glossary: Mapping[str, str] | None = None,
        warning_flags: Sequence[RuleFlag | PersistedRuleFlag] = (),
    ) -> list[JudgeVote]:
        """Collect one independent vote per role while preserving configured role order."""
        payload = json.dumps(self._build_payload(pair, glossary, warning_flags), ensure_ascii=False)
        results = await asyncio.gather(
            *(agent.run(payload) for _, agent in self._agents.values()),
            return_exceptions=True,
        )
        return [
            self._to_vote(role, model_name, result)
            for (role, (model_name, _)), result in zip(self._agents.items(), results, strict=True)
        ]

    @staticmethod
    def _build_payload(
        pair: TranslatedPair,
        glossary: Mapping[str, str] | None,
        warning_flags: Sequence[RuleFlag | PersistedRuleFlag],
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "question_english": pair.question_english,
            "answer_english": pair.answer_english,
            "question_vietnamese": pair.question_vietnamese,
            "answer_vietnamese": pair.answer_vietnamese,
            "question_type": pair.question_type,
        }
        if glossary:
            for field, text in (("question", pair.question_english), ("answer", pair.answer_english)):
                matches = {name: target for name, target in glossary.items() if mentions_term(text, name)}
                if matches:
                    payload[f"{field}_glossary"] = matches
        if warning_flags:
            payload["warnings"] = [
                {"rule": str(flag.rule), "field": str(flag.field), "details": list(flag.details)}
                for flag in warning_flags
            ]
        return payload

    @staticmethod
    def _to_vote(role: str, model_name: str, result: AgentRunResult[JudgeOutput] | BaseException) -> JudgeVote:
        if not isinstance(result, BaseException):
            output = result.output
            return JudgeVote(
                role=role,
                model=model_name,
                status="valid",
                vote=output.vote,
                reason=output.reason,
                correction=output.correction,
            )
        # Cancellation and other BaseExceptions must stop the run, not become a vote.
        if not isinstance(result, Exception):
            raise result
        # A malformed output is "invalid"; ModelAPIError and other provider failures are "error".
        status = "invalid" if isinstance(result, (UnexpectedModelBehavior, ValidationError)) else "error"
        return JudgeVote(role=role, model=model_name, status=status, error=str(result) or type(result).__name__)
