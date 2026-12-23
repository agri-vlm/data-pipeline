"""Pages and endpoints to browse runs: their rows, rejected rows and reports."""

from fastapi import APIRouter

router = APIRouter(prefix="/runs", tags=["runs"])
