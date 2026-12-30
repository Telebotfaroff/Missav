"""Random profile runner starts work incrementally and waits between profiles."""
import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from missav.bot import MediaBot
from missav.core.models import SearchPage, Video, VideoQuality


class RandomModelBotTests(unittest.IsolatedAsyncioTestCase):
    async def test_runner_waits_for_current_upload_and_ignores_completed_duplicates(self):
        bot = object.__new__(MediaBot)
        bot._model_run_stop = asyncio.Event()
        bot._queue_claim_lock = asyncio.Lock()
        bot._has_delivery_destination = lambda: True
        status_polled = threading.Event()
        released = threading.Event()
        directory_advanced = asyncio.Event()
        list_calls = []
        quality = VideoQuality("720p", "https://example.test/media")

        async def directory(site, stats):
            yield [("model-a", "A")]
            directory_advanced.set()
            yield [("model-b", "B")]

        async def list_page(url):
            list_calls.append(url)
            card = Video("demo", url, url, url, qualities=(quality,))
            return SearchPage("demo", url, (card,))

        async def get_video(url):
            return Video("demo", url, url, url, qualities=(quality,))

        async def enqueue(video, quality, *, chat_id):
            if video.url == "model-a":
                return SimpleNamespace(id=1, status="queued"), True
            return SimpleNamespace(id=2, status="completed"), False

        def statuses(ids):
            status_polled.set()
            self.assertEqual(set(ids), {1})
            return {1: "completed" if released.is_set() else "running"}

        bot._iter_model_profile_pages = directory
        adapter = SimpleNamespace(list_page=list_page, get_video=get_video)
        bot.registry = SimpleNamespace(get=lambda site: adapter)
        bot._enqueue_job = enqueue
        bot.job_store = SimpleNamespace(get_statuses=statuses)
        message = SimpleNamespace(chat=SimpleNamespace(id=123), reply_text=AsyncMock())
        stats = {"site": "DEMO", "completed_uploads": 0, "errors": 0}
        task = asyncio.create_task(bot._run_random_models(message, "demo", stats))
        try:
            await asyncio.wait_for(directory_advanced.wait(), 1)
            self.assertTrue(await asyncio.to_thread(status_polled.wait, 1))
            self.assertEqual(list_calls, ["model-a"])
            released.set()
            await asyncio.wait_for(task, 4)
            self.assertEqual(list_calls, ["model-a", "model-b"])
            self.assertEqual(stats["models_processed"], 2)
            self.assertEqual(stats["completed_uploads"], 1)
            self.assertEqual(stats["model"]["duplicates"], 1)
            self.assertEqual(stats["phase"], "Finished")
            message.reply_text.assert_not_awaited()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
