"""Endpoints that start the translation of a new run."""

from fastapi import APIRouter

router = APIRouter(prefix="/translation", tags=["translation"])
