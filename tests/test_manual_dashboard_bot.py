"""Tests for explicit submissions and the manual-only notification contract."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from missav.bot import MediaBot


class ManualDashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = object.__new__(MediaBot)
        self.bot.progress_notifications = False
        self.bot._queue_dashboards = {}
        self.bot._live_transfers = {}
        self.bot._queue_worker_task = None
        self.bot.job_store = MagicMock()
        self.bot.job_store.counts.return_value = {"queued": 1, "running": 0, "completed": 0}
        self.bot.job_store.list_jobs.return_value = []
        self.bot.app = SimpleNamespace(send_message=AsyncMock())
        self.bot._queue_dashboard_markup = MagicMock(return_value="refresh-markup")
        self.message = SimpleNamespace(chat=SimpleNamespace(id=5),
            edit_text=AsyncMock(), reply_text=AsyncMock())

    async def test_accepted_download_shows_dashboard_in_manual_mode(self):
        self.bot._has_delivery_destination = lambda: True
        self.bot._enqueue_job = AsyncMock(return_value=(SimpleNamespace(id=42), True))
        await self.bot._enqueue_download(self.message, SimpleNamespace(title="sample"), object())
        self.message.edit_text.assert_awaited_once()
        text = self.message.edit_text.await_args.args[0]
        self.assertIn("Added to queue · #42 · sample", text)
        self.assertEqual(self.message.edit_text.await_args.kwargs["reply_markup"], "refresh-markup")
        self.message.reply_text.assert_not_awaited()

    async def test_manual_command_and_refresh_work_without_cached_message(self):
        await self.bot._show_manual_transfer(self.message)
        await self.bot._show_manual_transfer(self.message, edit=True)
        self.message.reply_text.assert_awaited_once()
        self.message.edit_text.assert_awaited_once()

    async def test_background_update_sends_nothing(self):
        await self.bot._ensure_queue_dashboard(5)
        await self.bot._update_queue_dashboard(5, download="50%")
        self.bot.app.send_message.assert_not_awaited()
        self.message.edit_text.assert_not_awaited()
