"""Translate one English pair with the configured model."""

import json

from pydantic_ai import Agent
from pydantic_ai.models import Model

from src.ingestion.curated_pair import CuratedPair
from src.runs.policy import describe_model
from src.translation.glossary import match_glossary_terms
from src.translation.schema import TranslatedPair, TranslationRequest, TranslationSettings, VietnamesePair


class Translator:
    """Send the matching glossary terms and any previous translation to the model."""

    def __init__(self, model: Model, settings: TranslationSettings) -> None:
        self.settings = settings
        self._model = model
        self._agent = Agent(model, instructions=settings.prompt, output_type=VietnamesePair, retries=0)

    @property
    def policy(self) -> dict[str, object]:
        return {**self.settings.model_dump(mode="json"), **describe_model(self._model)}

    async def translate(
        self, request: TranslationRequest, pair: CuratedPair, glossary: dict[str, str], previous: TranslatedPair | None
    ) -> TranslatedPair:
        payload: dict[str, object] = {
            "question_english": pair.question_english,
            "answer_english": pair.answer_english,
            **match_glossary_terms(pair, glossary),
        }
        if previous:
            payload["previous_translation"] = previous.model_dump(include=set(VietnamesePair.model_fields))
            payload["repair_feedback"] = request.repair_feedback
        result = await self._agent.run(json.dumps(payload, ensure_ascii=False))
        return TranslatedPair(
            **pair.model_dump(),
            **result.output.model_dump(),
            run_id=request.run_id,
            batch_id=request.batch_id,
            attempt=2 if previous else 1,
            repair_feedback=request.repair_feedback,
        )
