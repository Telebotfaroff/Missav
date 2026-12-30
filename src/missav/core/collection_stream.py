"""Bounded producer/consumer pipeline for paginated collections."""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)


async def stream_collection(first_page, fetch_page, process_item, *, root_url, limit, workers, stats, max_pages=None):
    """Scan incrementally; resolve and enqueue cards concurrently with pagination.

    The limit applies to distinct discovered entries, not successful deliveries.
    The supplied first page is reused rather than fetched twice.
    """
    workers = max(1, workers)
    pending = asyncio.Queue(maxsize=workers * 2)
    sentinel = object()
    seen_pages = {root_url}
    seen_items = set()
    stats.update(phase="Scanning", pages=0, discovered=0, queued=0,
                 duplicates=0, repeated=0, errors=0, scan_error="")

    async def produce():
        page = first_page
        while True:
            stats["pages"] += 1
            for item in page.items:
                if item.url in seen_items:
                    stats["repeated"] += 1
                    continue
                if limit is not None and stats["discovered"] >= limit:
                    break
                seen_items.add(item.url)
                stats["discovered"] += 1
                await pending.put(item)
            if limit is not None and stats["discovered"] >= limit:
                break
            next_url = page.next_url
            if not next_url or next_url in seen_pages:
                break
            if max_pages is not None and stats["pages"] >= max_pages:
                stats["scan_error"] = "Page limit reached"
                break
            seen_pages.add(next_url)
            try:
                page = await fetch_page(next_url)
            except Exception as exc:
                stats["scan_error"] = type(exc).__name__
                log.exception("Collection pagination failed; already discovered items will finish")
                break
        stats["phase"] = "Resolving"
        for _ in range(workers):
            await pending.put(sentinel)

    async def consume():
        while True:
            item = await pending.get()
            if item is sentinel:
                return
            try:
                created = await process_item(item)
            except Exception:
                stats["errors"] += 1
                log.exception("Could not enqueue a collection item")
            else:
                if created:
                    stats["queued"] += 1
                else:
                    stats["duplicates"] += 1

    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(produce())
            for _ in range(workers):
                group.create_task(consume())
    except asyncio.CancelledError:
        stats["phase"] = "Cancelled"
        raise
    except Exception:
        stats["phase"] = "Failed"
        raise
    else:
        stats["phase"] = "Partial" if stats["scan_error"] else "Finished"
