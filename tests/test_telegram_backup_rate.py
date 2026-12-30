import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from missav.core.telegram_backup import (
    BACKUP_MARKER, TelegramBackupManager, create_backup_archive,
)


class FakeApp:
    def __init__(self, archive=None):
        self.archive = archive
        self.calls = []
        self.pinned = None
        if archive:
            self.pinned = SimpleNamespace(id=2, caption=BACKUP_MARKER + "test\nids=2,1", document=True)

    async def get_chat(self, channel):
        self.calls.append("get_chat")
        return SimpleNamespace(pinned_message=self.pinned)

    async def get_messages(self, *args, **kwargs):
        self.calls.append("get_messages")
        return None

    async def download_media(self, message, file_name):
        self.calls.append("download_media")
        shutil.copyfile(self.archive, file_name)
        return file_name

    async def send_document(self, **kwargs):
        self.calls.append("send_document")
        return SimpleNamespace(id=3)

    async def edit_message_caption(self, **kwargs):
        self.calls.append("edit_message_caption")

    async def pin_chat_message(self, **kwargs):
        self.calls.append("pin_chat_message")


class BackupRateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.db = self.path / "jobs.sqlite3"
        self.settings = self.path / "settings.json"
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE jobs(id INTEGER)")
            conn.execute("INSERT INTO jobs VALUES (1)")

    def manager(self, app):
        return TelegramBackupManager(app=app, channel_id=123, database_path=self.db,
            settings_path=self.settings, backup_dir=self.path / "backups")

    async def test_pinned_restore_does_not_request_older_backups(self):
        archive = create_backup_archive(self.db, self.settings, self.path / "remote")
        app = FakeApp(archive)
        manager = self.manager(app)
        self.assertTrue(await manager.restore_latest())
        self.assertEqual(manager.restore_status, "restored")
        self.assertEqual(app.calls, ["get_chat", "download_media"])

    async def test_unchanged_backup_skips_all_network_calls_after_restart(self):
        app = FakeApp()
        self.assertTrue(await self.manager(app).backup_now())
        app.calls.clear()
        self.assertTrue(await self.manager(app).backup_now())
        self.assertEqual(app.calls, [])
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO jobs VALUES (2)")
        self.assertTrue(await self.manager(app).backup_now())
        self.assertIn("send_document", app.calls)
