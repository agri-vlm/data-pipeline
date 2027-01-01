"""Run the calls of one wave, one after another for live delivery or together for batch delivery."""

import asyncio
from collections.abc import Coroutine, Sequence
from typing import Any

from src.inference.provider_batches import BatchInterrupted


async def run_wave[T](calls: Sequence[Coroutine[Any, Any, T]], *, together: bool) -> list[T]:
    """Run one wave of calls and return their results in the order of the calls.

    Live delivery (`together=False`) runs one call after another and stops at the first failure.
    Batch delivery starts all calls, waits for all, and raises the first failure, a `BatchInterrupted` first.
    """
    if not together:
        results = []
        for index, call in enumerate(calls):
            try:
                results.append(await call)
            except BaseException:
                for remaining in calls[index + 1 :]:
                    remaining.close()
                raise
        return results
    gathered = await asyncio.gather(*calls, return_exceptions=True)
    failures = [result for result in gathered if isinstance(result, BaseException)]
    if failures:
        raise next((failure for failure in failures if isinstance(failure, BatchInterrupted)), failures[0])
    return [result for result in gathered if not isinstance(result, BaseException)]
