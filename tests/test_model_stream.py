import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from missav.core.job_store import JobStore
from missav.core.collection_stream import stream_collection
from missav.core.model_stream import run_model_pipeline
from missav.core.transfer_dashboard import render_transfer_center


class ModelPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_model_starts_while_directory_next_page_is_loading(self):
        fetching_next = asyncio.Event()
        release_next = asyncio.Event()
        processing = asyncio.Event()
        release_model = asyncio.Event()
        order = []

        async def pages():
            yield [("a", "A")]
            fetching_next.set()
            await release_next.wait()
            yield [("b", "B"), ("a", "duplicate")]

        async def process(url, _name):
            order.append(url)
            if url == "a":
                processing.set()
                await release_model.wait()

        stats = {}
        task = asyncio.create_task(run_model_pipeline(pages(), process,
            stop=asyncio.Event(), stats=stats))
        await asyncio.wait_for(processing.wait(), 1)
        await asyncio.wait_for(fetching_next.wait(), 1)
        release_next.set()
        await asyncio.sleep(0)
        self.assertEqual(order, ["a"])
        release_model.set()
        await task
        self.assertEqual(order, ["a", "b"])
        self.assertEqual(stats["profiles_discovered"], 2)
        self.assertEqual(stats["models_processed"], 2)

    async def test_dlstop_cancels_discovery_but_finishes_current_model(self):
        stop = asyncio.Event()
        processing = asyncio.Event()
        release = asyncio.Event()
        discovering = asyncio.Event()
        discovery_cancelled = asyncio.Event()
        order = []

        async def pages():
            yield [("a", "A")]
            discovering.set()
            try:
                await asyncio.Event().wait()
            finally:
                discovery_cancelled.set()

        async def process(url, _name):
            order.append(url)
            processing.set()
            await release.wait()

        task = asyncio.create_task(run_model_pipeline(pages(), process, stop=stop, stats={}))
        await processing.wait()
        await discovering.wait()
        stop.set()
        await asyncio.wait_for(discovery_cancelled.wait(), 1)
        self.assertFalse(task.done())
        release.set()
        await asyncio.wait_for(task, 1)
        self.assertEqual(order, ["a"])

    async def test_discovery_failure_processes_already_buffered_profiles(self):
        order, stats = [], {}
        async def pages():
            yield [("a", "A")]
            raise OSError("unavailable")
        async def process(url, name):
            order.append(url)
        await run_model_pipeline(pages(), process, stop=asyncio.Event(), stats=stats)
        self.assertEqual(order, ["a"])
        self.assertEqual(stats["directory_error"], "OSError")

    async def test_external_cancel_interrupts_current_and_directory(self):
        current = asyncio.Event()
        directory = asyncio.Event()
        cancelled = asyncio.Event()
        async def pages():
            yield [("a", "A")]
            directory.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        async def process(url, name):
            current.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(run_model_pipeline(pages(), process,
            stop=asyncio.Event(), stats={}))
        await current.wait()
        await directory.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cancelled.is_set())

    async def test_model_page_cap_does_not_change_manual_default(self):
        stats = {}
        async def fetch(url):
            self.fail("model page cap should stop further fetches")
        await stream_collection(SimpleNamespace(items=[SimpleNamespace(url="item")], next_url="p2"),
            fetch, lambda item: asyncio.sleep(0, result=True), root_url="p1", limit=None,
            workers=1, stats=stats, max_pages=1)
        self.assertEqual(stats["queued"], 1)
        self.assertEqual(stats["scan_error"], "Page limit reached")

    async def test_profile_buffer_does_not_scan_every_page_upfront(self):
        current = asyncio.Event()
        page_count = 0
        async def pages():
            nonlocal page_count
            for i in range(100):
                page_count += 1
                yield [(str(i), str(i))]
        async def process(url, name):
            current.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(run_model_pipeline(pages(), process,
            stop=asyncio.Event(), stats={}, buffer_size=2))
        await current.wait()
        await asyncio.sleep(0.01)
        self.assertLessEqual(page_count, 4)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task


class ModelStatsTests(unittest.TestCase):
    def test_bulk_status_reads_across_chunks(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            job, _ = store.enqueue(kind="demo", source="demo", dedupe_key="demo", payload={})
            store.set_status(job.id, "completed")
            self.assertEqual(store.get_statuses([job.id, *range(100, 701)]), {job.id: "completed"})
            self.assertEqual(store.get_statuses([]), {})

    def test_manual_dashboard_shows_model_stats(self):
        text = render_transfer_center(counts={}, transfers=[], queued=[], worker_online=True,
            model_stats={"site": "DEMO", "phase": "Processing model", "directory_pages": 2,
                "profiles_discovered": 10, "current_model": "Example", "model": {"pages": 1, "queued": 3}})
        self.assertIn("RANDOM MODEL RUN", text)
        self.assertIn("Profiles: **10**", text)
        self.assertIn("Example", text)
        self.assertIn("Added: 3", text)
