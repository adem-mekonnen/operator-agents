"""Heartbeat scheduler — runs workers in a loop with graceful shutdown."""
from __future__ import annotations

import asyncio
from typing import Callable


async def tick(
    *workers: Callable,
    interval_seconds: float = 5.0,
    max_ticks: int = 1,
) -> int:
    """Run each worker once per tick. Returns number of ticks completed."""
    done = 0
    for _ in range(max_ticks):
        for w in workers:
            try:
                await w()
            except Exception:
                pass  # worker-level error must not kill the scheduler
        done += 1
        if max_ticks > 1:
            await asyncio.sleep(interval_seconds)
    return done
