"""Endpoints that start stage 1 (data gen) for a new run."""

from fastapi import APIRouter

router = APIRouter(prefix="/generation", tags=["generation"])
