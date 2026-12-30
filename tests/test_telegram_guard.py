import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from missav.core.telegram_guard import TelegramGuard


class FloodWait(Exception):
    def __init__(self, value):
        self.value = value


class TelegramGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.guard = TelegramGuard(self.path, "123:example")

    async def test_cooldown_persists_after_restart_and_blocks_new_requests(self):
        self.guard.record(FloodWait(300), "test")
        restarted = TelegramGuard(self.path, "123:example")
        with restarted.single_instance():
            self.assertGreater(restarted.remaining(), 299)
            calls = []
            async def request():
                calls.append(1)
            task = asyncio.create_task(restarted.call(request))
            await asyncio.sleep(0.01)
            self.assertEqual(calls, [])
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_floodwait_retry_respects_cooldown(self):
        calls = []
        async def request():
            calls.append(1)
            if len(calls) == 1:
                raise FloodWait(60)
            return "ok"
        task = asyncio.create_task(self.guard.call(request))
        await asyncio.sleep(0.01)
        self.assertEqual(calls, [1])
        self.assertGreater(self.guard.remaining(), 59)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_retry_after_full_requested_delay(self):
        attempts = []
        delays = []
        async def request():
            attempts.append(1)
            if len(attempts) == 1:
                raise FloodWait(30)
            return "ok"

        async def finish_wait(delay):
            delays.append(delay)
            self.guard.state["blocked_until"] = 0
            self.guard._next_request = 0

        with patch("missav.core.telegram_guard.asyncio.sleep", finish_wait):
            self.assertEqual(await self.guard.call(request), "ok")
        self.assertEqual(len(attempts), 2)
        self.assertGreaterEqual(delays[0], 30)

    async def test_startup_does_not_repeat_authorization_during_floodwait(self):
        class App:
            is_connected = False
            calls = 0
            async def start(self):
                self.calls += 1
                raise FloodWait(90)
        app = App()
        task = asyncio.create_task(self.guard.start(app))
        await asyncio.sleep(0.01)
        self.assertEqual(app.calls, 1)
        self.assertGreater(self.guard.remaining(), 89)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_lock_rejects_second_instance(self):
        other = TelegramGuard(self.path, "123:example")
        with self.guard.single_instance():
            with self.assertRaisesRegex(RuntimeError, "Another bot instance"):
                with other.single_instance():
                    pass
        with other.single_instance():
            pass

    async def test_command_cache_survives_restart(self):
        commands = [SimpleNamespace(command="start", description="Start")]
        self.assertTrue(self.guard.commands_changed(commands))
        self.guard.remember_commands(commands)
        with TelegramGuard(self.path, "123:example").single_instance():
            restarted = TelegramGuard(self.path, "123:example")
            restarted._load_state()
            self.assertFalse(restarted.commands_changed(commands))

    async def test_non_flood_error_is_not_retried(self):
        async def request():
            raise ValueError("bad request")
        with self.assertRaisesRegex(ValueError, "bad request"):
            await self.guard.call(request)
        self.assertEqual(self.guard.remaining(), 0)

    async def test_media_operation_does_not_hold_admission_lock(self):
        self.guard.interval = 0
        entered = asyncio.Event()
        release = asyncio.Event()
        async def media():
            entered.set()
            await release.wait()
        task = asyncio.create_task(self.guard.call(media))
        await entered.wait()
        async def command():
            return "ok"
        self.assertEqual(await asyncio.wait_for(self.guard.call(command), 0.2), "ok")
        release.set()
        await task


if __name__ == "__main__":
    unittest.main()
