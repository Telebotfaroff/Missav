import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from missav.bot import MediaBot
from missav.core.models import SearchPage, Video, VideoQuality


class BatchBotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = object.__new__(MediaBot)
        self.bot._pages = {}
        self.bot._videos = {}
        self.bot._batch_limits = {}
        self.bot._batch_runs = {}
        self.bot._batch_producer_tasks = set()
        self.bot._batch_scan_status = {}
        self.bot._queue_worker_shutdown = False
        self.bot._queue_claim_lock = asyncio.Lock()
        self.bot._queue_wakeup = asyncio.Event()
        self.bot._has_delivery_destination = lambda: True
        self.root = "https://1porn.tv/category/example/"
        self.item = Video("1porn", "sample-id", "Example", "https://example.test/video",
                          qualities=(VideoQuality("720p", "https://example.test/media"),))
        self.page = SearchPage("1porn", self.root, (self.item,), next_url=self.root + "?page=2")
        self.adapter = SimpleNamespace(list_page=AsyncMock(return_value=self.page),
                                       get_video=AsyncMock(return_value=self.item))
        self.bot.registry = SimpleNamespace(get=lambda site: self.adapter)
        self.message = SimpleNamespace(chat=SimpleNamespace(id=1), reply_text=AsyncMock())
        self.bot._show_manual_transfer = AsyncMock()
        self.bot._enqueue_job = AsyncMock(return_value=(SimpleNamespace(id=10), True))

    async def asyncTearDown(self):
        await self.bot._stop_batch_producers()

    async def test_listing_preview_only_fetches_the_first_page(self):
        await self.bot._handle_url(self.message, self.root)
        self.adapter.list_page.assert_awaited_once_with(self.root)
        self.adapter.get_video.assert_not_awaited()
        self.message.reply_text.assert_awaited_once()
        self.assertIn("First page: 1", self.message.reply_text.await_args.args[0])
        self.assertEqual(len(self.bot._pages), 1)

    async def test_background_batch_enqueues_before_next_page_finishes(self):
        next_started = asyncio.Event()
        release_next = asyncio.Event()
        enqueued = asyncio.Event()
        async def fetch(url):
            next_started.set()
            await release_next.wait()
            return SearchPage("1porn", url, ())
        async def enqueue(*args, **kwargs):
            enqueued.set()
            return SimpleNamespace(id=10), True
        self.adapter.list_page.side_effect = fetch
        self.bot._enqueue_job.side_effect = enqueue
        await self.bot._run_batch(self.message, self.page, cached_first=self.item)
        await asyncio.wait_for(next_started.wait(), 1)
        await asyncio.wait_for(enqueued.wait(), 1)
        self.bot._show_manual_transfer.assert_awaited_once()
        self.adapter.get_video.assert_not_awaited()  # already resolved during quality selection
        self.assertTrue(self.bot._batch_producer_tasks)
        release_next.set()
        await asyncio.gather(*list(self.bot._batch_producer_tasks))
        self.assertEqual(self.bot._batch_scan_status["1"]["queued"], 1)
        self.assertEqual(self.bot._batch_scan_status["1"]["phase"], "Finished")
