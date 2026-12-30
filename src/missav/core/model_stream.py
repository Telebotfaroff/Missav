"""Bounded, incremental profile discovery with one active profile at a time."""
from __future__ import annotations

import asyncio
import logging
import random

log = logging.getLogger(__name__)


async def run_model_pipeline(profile_pages, process_model, *, stop, stats, buffer_size=64):
    """Randomize each newly discovered directory page, then process its profiles.

    A bounded buffer lets directory discovery overlap work on the current
    profile. Stopping interrupts discovery immediately but lets the active
    profile finish. External task cancellation interrupts both.
    """
    pending = asyncio.Queue(maxsize=max(1, buffer_size))
    sentinel = object()
    seen = set()
    stats.update(directory_pages=0, profiles_discovered=0, directory_active=True,
                 directory_error="", models_started=0, models_processed=0)

    async def discover():
        try:
            async for profiles in profile_pages:
                if stop.is_set():
                    break
                stats["directory_pages"] += 1
                unique = []
                for url, name in profiles:
                    if url not in seen:
                        seen.add(url)
                        unique.append((url, name))
                random.shuffle(unique)
                stats["profiles_discovered"] += len(unique)
                for profile in unique:
                    if stop.is_set():
                        return
                    await pending.put(profile)
                # Let the consumer begin before requesting another page.
                await asyncio.sleep(0)
        except Exception as exc:
            stats["directory_error"] = type(exc).__name__
            log.exception("Model directory discovery stopped; buffered profiles remain available")
        finally:
            stats["directory_active"] = False
        await pending.put(sentinel)

    producer = asyncio.create_task(discover(), name="model-directory-discovery")

    async def stop_discovery():
        await stop.wait()
        producer.cancel()

    watcher = asyncio.create_task(stop_discovery(), name="model-discovery-stop")
    try:
        while not stop.is_set():
            try:
                item = await asyncio.wait_for(pending.get(), timeout=0.5)
            except TimeoutError:
                continue
            if item is sentinel or stop.is_set():
                break
            stats["models_started"] += 1
            await process_model(*item)
            stats["models_processed"] += 1
    finally:
        producer.cancel()
        watcher.cancel()
        await asyncio.gather(producer, watcher, return_exceptions=True)
        stats["directory_active"] = False
