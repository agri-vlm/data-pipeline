"""Endpoints that start stage 2 (validator) on a run; human review queue actions are deferred to Phase 2."""

import csv

from fastapi import APIRouter, HTTPException, Request
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior

from src.runs.store import RunConflict
from src.validation.schema import ValidationRequest, ValidationSummary
from src.validation.service import ValidationService

router = APIRouter(prefix="/validation", tags=["validation"])


@router.post("", response_model_exclude_none=True)
async def validate(body: ValidationRequest, request: Request) -> ValidationSummary:
    """Validate selected pairs from a translated batch and resume saved verdicts."""
    service: ValidationService | None = request.app.state.validation
    if service is None:
        raise HTTPException(503, "Configure validation, judge models, translation_rules and glossary first")
    try:
        return await service.validate(body)
    except (ModelAPIError, UnexpectedModelBehavior) as error:
        raise HTTPException(502, "Validation failed. Retry the same selection to resume.") from error
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error
    except (FileNotFoundError, csv.Error) as error:
        raise HTTPException(503, "Cannot read the configured validation inputs") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
