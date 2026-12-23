"""Endpoints that start stage 2 (validator) on a run; human review queue actions are deferred to Phase 2."""

from fastapi import APIRouter

router = APIRouter(prefix="/validation", tags=["validation"])
