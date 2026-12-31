"""Translate selected pairs from the configured English dataset."""

import csv

import duckdb
from fastapi import APIRouter, HTTPException, Request
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior

from src.runs.store import RunConflict
from src.translation.schema import TranslatedPair, TranslationRequest
from src.translation.service import TranslationService

router = APIRouter(prefix="/translation", tags=["translation"])


@router.post("", response_model_exclude_none=True)
async def translate(batch: TranslationRequest, request: Request) -> list[TranslatedPair]:
    """Translate selected pairs or repair one pair from a prior batch."""
    service: TranslationService | None = request.app.state.runtimes.current.translation
    if service is None:
        raise HTTPException(503, "Configure models.translation, translation and glossary first")
    try:
        return await service.translate(batch)
    except (ModelAPIError, UnexpectedModelBehavior) as error:
        raise HTTPException(502, "Translation failed. Retry the same selection to resume.") from error
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error
    except (FileNotFoundError, duckdb.Error, csv.Error) as error:
        raise HTTPException(503, "Cannot read the configured translation inputs") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
