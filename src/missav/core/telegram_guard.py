"""Conservative Telegram request admission and persistent FloodWait handling."""
from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import math
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

log = logging.getLogger(__name__)
_background = ContextVar("telegram_background", default=False)


@contextmanager
def background_requests():
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


def flood_seconds(exc: Exception) -> float | None:
    if type(exc).__name__ != "FloodWait":
        return None
    for name in ("value", "x", "seconds"):
        value = getattr(exc, name, None)
        if value is not None:
            try:
                seconds = float(value)
                if math.isfinite(seconds):
                    return max(1.0, seconds)
            except (ValueError, TypeError):
                continue
    return None


class TelegramGuard:
    """Share a conservative cooldown across control, delivery and backup calls."""

    def __init__(self, directory: Path, bot_token: str, *, interval: float = 1.1):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        identity = hashlib.sha256(bot_token.split(":", 1)[0].encode()).hexdigest()[:16]
        self.state_path = directory / f".telegram-{identity}.json"
        self.lock_path = directory / ".telegram-session.lock"
        self.interval = max(1.0, interval)
        self._lock = asyncio.Lock()
        self._next_request = 0.0
        self._foreground = 0
        self.state = {}

    def _load_state(self):
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(state, dict):
                self.state = state
        except (OSError, ValueError):
            pass

    def _save_state(self):
        try:
            temporary = self.state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.state), encoding="utf-8")
            os.replace(temporary, self.state_path)
        except OSError:
            log.warning("Could not persist Telegram guard state", exc_info=True)

    @contextmanager
    def single_instance(self):
        # Linux (BotNext, VPS and Colab): a kernel lock is released even on crash.
        import fcntl
        with self.lock_path.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Another bot instance holds the Telegram session lock") from exc
            self._load_state()
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def remaining(self) -> float:
        return max(0.0, float(self.state.get("blocked_until", 0)) - time.time())

    def record(self, exc: Exception, action: str) -> float | None:
        seconds = flood_seconds(exc)
        if seconds is None:
            return None
        deadline = time.time() + seconds + 1.0
        if deadline > float(self.state.get("blocked_until", 0)):
            self.state["blocked_until"] = deadline
            self._save_state()
        log.warning("Telegram %s FloodWait: respecting %.0fs cooldown", action, seconds)
        return seconds

    async def admit(self, *, background: bool = False):
        if not background:
            self._foreground += 1
        try:
            while True:
                async with self._lock:
                    delay = max(self.remaining(), self._next_request - time.monotonic())
                    if background and self._foreground:
                        delay = max(delay, 0.1)
                    if delay <= 0:
                        self._next_request = time.monotonic() + self.interval
                        return
                # No lock held while sleeping or performing a Telegram operation.
                await asyncio.sleep(delay)
        finally:
            if not background:
                self._foreground -= 1

    async def call(self, operation, *args, background=False, retry=True, **kwargs):
        while True:
            await self.admit(background=background)
            try:
                return await operation(*args, **kwargs)
            except Exception as exc:
                if self.record(exc, getattr(operation, "__name__", "request")) is None or not retry:
                    raise

    def install(self, app):
        # Do not throttle MTProto file chunks: guard high-level API operations.
        methods = (
            "send_message", "send_photo", "edit_message_text", "edit_message_caption",
            "send_video", "send_document", "delete_messages", "pin_chat_message",
            "get_chat", "get_messages", "get_chat_member", "get_me",
            "set_bot_commands", "download_media", "answer_callback_query",
            "edit_message_reply_markup",
        )
        for name in methods:
            original = getattr(app, name, None)
            if original is None:
                continue

            @functools.wraps(original)
            async def guarded(*args, _original=original, _name=name, **kwargs):
                # Callback answers expire quickly; do not replay them after a FloodWait.
                return await self.call(
                    _original, *args,
                    background=_background.get() or _name in {"send_document", "pin_chat_message", "download_media"},
                    retry=_name != "answer_callback_query", **kwargs,
                )
            setattr(app, name, guarded)

    async def start(self, app):
        while True:
            await self.admit()
            try:
                return await app.start()
            except Exception as exc:
                if self.record(exc, "startup authorization") is None:
                    raise
                # A failed start may have opened the transport but not initialized
                # the dispatcher. Close only that transport before retrying.
                if getattr(app, "is_connected", False):
                    await app.disconnect()

    def commands_changed(self, commands) -> bool:
        return self.state.get("commands") != self._command_hash(commands)

    @staticmethod
    def _command_hash(commands):
        data = [(command.command, command.description) for command in commands]
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()

    def remember_commands(self, commands):
        self.state["commands"] = self._command_hash(commands)
        self._save_state()
