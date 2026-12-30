import asyncio
import unittest
from types import SimpleNamespace

from missav.core.collection_stream import stream_collection


def page(items, next_url=None):
    return SimpleNamespace(items=[SimpleNamespace(url=item) for item in items], next_url=next_url)


class CollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_items_processed_while_next_page_is_still_loading(self):
        next_started = asyncio.Event()
        release_next = asyncio.Event()
        first_processed = asyncio.Event()
        processed = []
        stats = {}

        async def fetch(url):
            next_started.set()
            await release_next.wait()
            return page(["b"])

        async def process(item):
            processed.append(item.url)
            first_processed.set()
            return True

        task = asyncio.create_task(stream_collection(page(["a"], "p2"), fetch, process,
            root_url="p1", limit=None, workers=2, stats=stats))
        await asyncio.wait_for(next_started.wait(), 1)
        await asyncio.wait_for(first_processed.wait(), 1)
        self.assertEqual(processed, ["a"])
        self.assertFalse(task.done())
        release_next.set()
        await task
        self.assertEqual(processed, ["a", "b"])
        self.assertEqual(stats["pages"], 2)
        self.assertEqual(stats["queued"], 2)

    async def test_limit_and_repeated_entries_across_pages(self):
        fetched, processed = [], []
        stats = {}
        async def fetch(url):
            fetched.append(url)
            return page(["a", "c", "d"], "p3")
        async def process(item):
            processed.append(item.url)
            return item.url != "b"
        await stream_collection(page(["a", "b"], "p2"), fetch, process,
            root_url="p1", limit=3, workers=1, stats=stats)
        self.assertEqual(fetched, ["p2"])
        self.assertEqual(processed, ["a", "b", "c"])
        self.assertEqual(stats["discovered"], 3)
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(stats["repeated"], 1)

    async def test_first_page_limit_never_fetches_another_page(self):
        async def fetch(url):
            self.fail("unnecessary page fetch")
        stats = {}
        await stream_collection(page(["a", "b"], "p2"), fetch,
            lambda item: asyncio.sleep(0, result=True),
            root_url="p1", limit=1, workers=2, stats=stats)
        self.assertEqual(stats["discovered"], 1)

    async def test_cycle_stops_without_refetch(self):
        fetched = []
        stats = {}
        async def fetch(url):
            fetched.append(url)
            return page(["b"], "p1")
        await stream_collection(page(["a"], "p2"), fetch,
            lambda item: asyncio.sleep(0, result=True),
            root_url="p1", limit=None, workers=2, stats=stats)
        self.assertEqual(fetched, ["p2"])
        self.assertEqual(stats["phase"], "Finished")

    async def test_page_failure_keeps_already_discovered_items(self):
        async def fetch(url):
            raise RuntimeError("network failure")
        stats = {}
        await stream_collection(page(["a"], "p2"), fetch,
            lambda item: asyncio.sleep(0, result=True),
            root_url="p1", limit=None, workers=2, stats=stats)
        self.assertEqual(stats["queued"], 1)
        self.assertEqual(stats["phase"], "Partial")
        self.assertEqual(stats["scan_error"], "RuntimeError")

    async def test_cancellation_stops_producer_and_consumers(self):
        entered = asyncio.Event()
        async def fetch(url):
            entered.set()
            await asyncio.Event().wait()
        stats = {}
        task = asyncio.create_task(stream_collection(page(["a"], "p2"), fetch,
            lambda item: asyncio.sleep(0, result=True),
            root_url="p1", limit=None, workers=2, stats=stats))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(stats["phase"], "Cancelled")

    async def test_pending_work_is_bounded(self):
        stats = {}
        started = asyncio.Event()
        release = asyncio.Event()
        async def process(item):
            started.set()
            await release.wait()
            return True
        async def fetch(url):
            self.fail("producer exceeded its buffer")
        task = asyncio.create_task(stream_collection(page([str(i) for i in range(100)], "p2"),
            fetch, process, root_url="p1", limit=None, workers=2, stats=stats))
        await started.wait()
        await asyncio.sleep(0)
        self.assertLessEqual(stats["discovered"], 7)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
