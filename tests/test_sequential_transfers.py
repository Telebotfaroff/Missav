"""Regression tests for strictly sequential media transfer admission."""
import asyncio
import unittest
from collections import deque
from types import SimpleNamespace

from missav.bot import MediaBot


class SequentialTransferTests(unittest.IsolatedAsyncioTestCase):
    def queue_stub(self, runner):
        jobs = deque([SimpleNamespace(id=1), SimpleNamespace(id=2)])
        claimed = []

        def claim():
            job = jobs.popleft() if jobs else None
            if job:
                claimed.append(job.id)
            return job

        bot = SimpleNamespace(
            _queue_worker_shutdown=False, _cancel_current_job=False,
            _active_job_id=None, _queue_claim_lock=asyncio.Lock(),
            _queue_wakeup=asyncio.Event(),
            _memory_budget=SimpleNamespace(can_start=lambda: True),
            job_store=SimpleNamespace(claim_next=claim),
            _run_queue_job=runner,
        )
        return bot, claimed

    async def test_next_job_not_claimed_until_cleanup(self):
        started = asyncio.Event()
        release = asyncio.Event()
        order = []

        async def run(job):
            order.append(("start", job.id))
            if job.id == 1:
                started.set()
                await release.wait()
            order.append(("cleanup", job.id))
            if job.id == 2:
                bot._queue_worker_shutdown = True

        bot, claimed = self.queue_stub(run)
        worker = asyncio.create_task(MediaBot._process_queue(bot))
        try:
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.sleep(0.02)
            self.assertEqual(claimed, [1])
            self.assertEqual(bot._active_job_id, 1)
            release.set()
            await asyncio.wait_for(worker, 2)
            self.assertEqual(order, [
                ("start", 1), ("cleanup", 1), ("start", 2), ("cleanup", 2),
            ])
            self.assertIsNone(bot._active_job_id)
        finally:
            if not worker.done():
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def test_cancel_interrupts_current_job_without_claiming_next(self):
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def run(job):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        bot, claimed = self.queue_stub(run)
        worker = asyncio.create_task(MediaBot._process_queue(bot))
        await asyncio.wait_for(started.wait(), 2)
        bot._cancel_current_job = True
        worker.cancel()
        await asyncio.wait_for(worker, 2)
        self.assertTrue(cleaned.is_set())
        self.assertEqual(claimed, [1])
        self.assertFalse(bot._cancel_current_job)
        self.assertIsNone(bot._active_job_id)

    async def test_both_destinations_wait_for_previous_post(self):
        started = asyncio.Event()
        release = asyncio.Event()
        order = []

        async def filenext():
            order.append("filenext upload")
            started.set()
            await release.wait()
            order.append("filenext post")

        async def telegram():
            order.append("telegram video")
            order.append("telegram thumbnail")

        async def status(*args, **kwargs):
            pass

        task = asyncio.create_task(MediaBot._upload_destinations_sequentially(
            "both", telegram, filenext, live={"uploads": {}},
            failures=[], update_upload_status=status,
        ))
        try:
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.sleep(0.02)
            self.assertEqual(order, ["filenext upload"])
            release.set()
            await asyncio.wait_for(task, 2)
            self.assertEqual(order, [
                "filenext upload", "filenext post", "telegram video", "telegram thumbnail",
            ])
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_failure_does_not_skip_other_destination(self):
        calls = []
        failures = []

        async def filenext():
            calls.append("filenext")
            raise RuntimeError("test failure")

        async def telegram():
            calls.append("telegram")

        async def status(*args, **kwargs):
            pass

        await MediaBot._upload_destinations_sequentially(
            "both", telegram, filenext, live={"uploads": {"FileNext": {}}},
            failures=failures, update_upload_status=status,
        )
        self.assertEqual(calls, ["filenext", "telegram"])
        self.assertEqual(len(failures), 1)

    async def test_single_destination_and_cancellation(self):
        calls = []

        async def filenext():
            calls.append("filenext")
            raise asyncio.CancelledError

        async def telegram():
            calls.append("telegram")

        async def status(*args, **kwargs):
            pass

        await MediaBot._upload_destinations_sequentially(
            "telegram", telegram, filenext, live={"uploads": {}},
            failures=[], update_upload_status=status,
        )
        self.assertEqual(calls, ["telegram"])
        calls.clear()
        with self.assertRaises(asyncio.CancelledError):
            await MediaBot._upload_destinations_sequentially(
                "both", telegram, filenext, live={"uploads": {}},
                failures=[], update_upload_status=status,
            )
        self.assertEqual(calls, ["filenext"])
