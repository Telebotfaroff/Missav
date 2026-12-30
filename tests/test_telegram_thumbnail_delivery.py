"""Standalone thumbnail posting is optional and never reuploads a sent video."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from missav.bot import MediaBot


class ThumbnailDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = object.__new__(MediaBot)
        self.bot._send_video_with_bot_client = AsyncMock(return_value="video-message")
        self.bot.app = SimpleNamespace(send_photo=AsyncMock())
        self.kwargs = {"chat_id": -100123, "video": "sample.mp4", "caption": "Sample caption"}

    async def test_video_and_photo_have_same_caption_and_destination(self):
        events = []
        async def send_video(**kwargs):
            events.append("video")
            return "video-message"
        async def send_photo(**kwargs):
            events.append("photo")
        self.bot._send_video_with_bot_client.side_effect = send_video
        self.bot.app.send_photo.side_effect = send_photo
        result = await self.bot._send_telegram_delivery(
            post_thumbnail=True, poster_path="poster.jpg", **self.kwargs)
        self.assertEqual(result, ("video-message", True))
        self.assertEqual(events, ["video", "photo"])
        self.bot.app.send_photo.assert_awaited_once_with(
            chat_id=-100123, photo="poster.jpg", caption="Sample caption")

    async def test_disabled_sends_video_only(self):
        result = await self.bot._send_telegram_delivery(
            post_thumbnail=False, poster_path="poster.jpg", **self.kwargs)
        self.assertEqual(result, ("video-message", None))
        self.bot._send_video_with_bot_client.assert_awaited_once()
        self.bot.app.send_photo.assert_not_awaited()

    async def test_video_failure_does_not_post_orphan_thumbnail(self):
        self.bot._send_video_with_bot_client.side_effect = RuntimeError("video failed")
        with self.assertRaisesRegex(RuntimeError, "video failed"):
            await self.bot._send_telegram_delivery(
                post_thumbnail=True, poster_path="poster.jpg", **self.kwargs)
        self.bot.app.send_photo.assert_not_awaited()

    async def test_photo_failure_does_not_reupload_video(self):
        self.bot.app.send_photo.side_effect = RuntimeError("photo failed")
        result = await self.bot._send_telegram_delivery(
            post_thumbnail=True, poster_path="poster.jpg", **self.kwargs)
        self.assertEqual(result, ("video-message", False))
        self.bot._send_video_with_bot_client.assert_awaited_once()
        self.bot.app.send_photo.assert_awaited_once()

    async def test_missing_poster_does_not_make_video_fail(self):
        result = await self.bot._send_telegram_delivery(
            post_thumbnail=True, poster_path=None, **self.kwargs)
        self.assertEqual(result, ("video-message", False))
        self.bot.app.send_photo.assert_not_awaited()

    def test_setting_on_by_default_and_off_persists(self):
        self.bot._user_settings = {}
        self.bot.filenext_uploader = SimpleNamespace(api_key="")
        self.bot.upload_chat_id = None
        self.bot.filenext_chat_id = None
        with tempfile.TemporaryDirectory() as directory:
            self.bot._settings_path = Path(directory) / "settings.json"
            self.bot._load_global_delivery_settings()
            self.assertTrue(self.bot.telegram_post_thumbnail)
            self.bot._set_telegram_post_thumbnail(False)
            self.bot._user_settings = self.bot._load_user_settings()
            self.bot._load_global_delivery_settings()
            self.assertFalse(self.bot.telegram_post_thumbnail)
            self.assertFalse(self.bot.progress_notifications)
