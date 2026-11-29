"""Connect simulated telemetry, hazard detection, warnings and repair tickets."""
import asyncio
import time

from generator.main import TICK_S
from .pipeline import Pipeline


async def run(fleet, publish):
    pipeline = Pipeline(publish)
    while True:
        now = time.time()
        for record in fleet.tick(now):
            pipeline.process(record, now)
        await asyncio.sleep(TICK_S)
