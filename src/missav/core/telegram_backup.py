"""Versioned Telegram-channel backups for the bot's SQLite state and preferences."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
BACKUP_MARKER = "MISSAV_DB_BACKUP|1|"
BACKUP_PREFIX = "missav-backup-"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_database(source_path: Path, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(source_path, timeout=30)) as source,
        closing(sqlite3.connect(target_path, timeout=30)) as target,
    ):
        source.backup(target)
        result = target.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"SQLite backup integrity check failed: {result}")


def create_backup_archive(
    database_path: str | Path,
    settings_path: str | Path,
    output_dir: str | Path,
) -> Path:
    """Create a consistent SQLite snapshot and package it with bot preferences."""
    database = Path(database_path)
    settings = Path(settings_path)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    archive_path = output / f"{BACKUP_PREFIX}{timestamp}.zip"

    with tempfile.TemporaryDirectory(prefix="missav-backup-") as temporary:
        staging = Path(temporary)
        snapshot = staging / "jobs.sqlite3"
        _snapshot_database(database, snapshot)
        files = {"jobs.sqlite3": _sha256(snapshot)}

        if settings.is_file():
            settings_copy = staging / "bot-settings.json"
            shutil.copy2(settings, settings_copy)
            files["bot-settings.json"] = _sha256(settings_copy)

        manifest = {
            "format": 1,
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "files": files,
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in (*files.keys(), "manifest.json"):
                archive.write(staging / name, arcname=name)

    return archive_path


def restore_backup_archive(
    archive_path: str | Path,
    database_path: str | Path,
    settings_path: str | Path,
) -> dict[str, Any]:
    """Validate an archive completely, then atomically replace local state files."""
    archive_path = Path(archive_path)
    database = Path(database_path)
    settings = Path(settings_path)

    with tempfile.TemporaryDirectory(prefix="missav-restore-") as temporary:
        staging = Path(temporary)
        with zipfile.ZipFile(archive_path) as archive:
            names = set(archive.namelist())
            if "manifest.json" not in names or "jobs.sqlite3" not in names:
                raise ValueError("Backup archive is missing its manifest or SQLite database")
            allowed = {"manifest.json", "jobs.sqlite3", "bot-settings.json"}
            if not names.issubset(allowed):
                raise ValueError("Backup archive contains unexpected files")
            archive.extractall(staging)

        manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("format") != 1 or not isinstance(manifest.get("files"), dict):
            raise ValueError("Unsupported backup manifest")
        for name, expected_hash in manifest["files"].items():
            if name not in {"jobs.sqlite3", "bot-settings.json"}:
                raise ValueError(f"Unexpected file in backup manifest: {name}")
            candidate = staging / name
            if not candidate.is_file() or _sha256(candidate) != expected_hash:
                raise ValueError(f"Backup checksum failed for {name}")

        snapshot = staging / "jobs.sqlite3"
        with closing(sqlite3.connect(snapshot)) as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not integrity or integrity[0] != "ok" or "jobs" not in tables:
                raise ValueError("Backup database failed SQLite validation")

        database.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{database}{suffix}")
            if sidecar.exists():
                sidecar.unlink()
        replacement = database.with_suffix(database.suffix + ".restore")
        shutil.copy2(snapshot, replacement)
        os.replace(replacement, database)

        settings_restored = "bot-settings.json" in manifest["files"]
        if settings_restored:
            settings.parent.mkdir(parents=True, exist_ok=True)
            replacement_settings = settings.with_suffix(settings.suffix + ".restore")
            shutil.copy2(staging / "bot-settings.json", replacement_settings)
            os.replace(replacement_settings, settings)

        return {
            "created_at": manifest.get("created_at"),
            "settings_restored": settings_restored,
        }


class TelegramBackupManager:
    """Restore the pinned backup and periodically publish fresh snapshots."""

    def __init__(
        self,
        *,
        app: Any,
        channel_id: int | str,
        database_path: str | Path,
        settings_path: str | Path,
        backup_dir: str | Path,
        interval_seconds: int = 600,
        retention: int = 10,
    ) -> None:
        self.app = app
        self.channel_id = channel_id
        self.database_path = Path(database_path)
        self.settings_path = Path(settings_path)
        self.backup_dir = Path(backup_dir)
        self.interval_seconds = max(60, interval_seconds)
        self.retention = max(2, retention)
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()

    async def _get_pinned_message(self):
        chat = await self.app.get_chat(self.channel_id)
        message = getattr(chat, "pinned_message", None)
        if message is None:
            message = await self.app.get_messages(self.channel_id, pinned=True)
        return chat, message

    @staticmethod
    def _history_ids(caption: str) -> list[int]:
        for line in caption.splitlines():
            if line.startswith("ids="):
                values = []
                for value in line[4:].split(","):
                    if value.isdigit():
                        values.append(int(value))
                return values
        return []

    async def restore_latest(self) -> bool:
        """Restore the newest valid backup, falling back through retained message IDs."""
        try:
            _chat, pinned = await self._get_pinned_message()
            if pinned is None:
                log.info("No pinned Missav backup found in Telegram storage channel")
                return False

            candidates = [pinned]
            caption = getattr(pinned, "caption", None) or ""
            if caption.startswith(BACKUP_MARKER):
                for message_id in self._history_ids(caption):
                    if message_id == getattr(pinned, "id", None):
                        continue
                    try:
                        older = await self.app.get_messages(self.channel_id, message_id)
                    except Exception:
                        log.exception("Could not fetch retained backup message %s", message_id)
                        continue
                    if older is not None:
                        candidates.append(older)

            self.backup_dir.mkdir(parents=True, exist_ok=True)
            for message in candidates:
                caption = getattr(message, "caption", None) or ""
                if (
                    not caption.startswith(BACKUP_MARKER)
                    or getattr(message, "document", None) is None
                ):
                    continue
                downloaded = await self.app.download_media(
                    message,
                    file_name=str(self.backup_dir / f"restore-{message.id}.zip"),
                )
                if not downloaded:
                    continue
                try:
                    result = await asyncio.to_thread(
                        restore_backup_archive,
                        downloaded,
                        self.database_path,
                        self.settings_path,
                    )
                    log.info(
                        "Restored Telegram backup message_id=%s created_at=%s settings=%s",
                        message.id,
                        result["created_at"],
                        result["settings_restored"],
                    )
                    return True
                except Exception:
                    log.exception("Retained backup message %s failed validation", message.id)
                finally:
                    Path(downloaded).unlink(missing_ok=True)
            log.warning("No valid Missav backup found in the retained Telegram backups")
            return False
        except Exception:
            log.exception("Could not restore Telegram database backup; keeping local state")
            return False

    async def backup_now(self) -> bool:
        async with self._lock:
            archive_path: Path | None = None
            try:
                _chat, previous = await self._get_pinned_message()
                previous_caption = getattr(previous, "caption", None) or ""
                previous_ids = (
                    self._history_ids(previous_caption)
                    if previous_caption.startswith(BACKUP_MARKER)
                    else []
                )
                if previous is not None and previous_caption.startswith(BACKUP_MARKER):
                    previous_ids.insert(0, previous.id)
                previous_ids = list(dict.fromkeys(previous_ids))

                archive_path = await asyncio.to_thread(
                    create_backup_archive,
                    self.database_path,
                    self.settings_path,
                    self.backup_dir,
                )
                timestamp = datetime.now(UTC).isoformat(timespec="seconds")
                message = await self.app.send_document(
                    chat_id=self.channel_id,
                    document=str(archive_path),
                    caption=f"{BACKUP_MARKER}{timestamp}",
                    disable_notification=True,
                )
                retained_ids = [message.id, *previous_ids][: self.retention]
                caption = (
                    f"{BACKUP_MARKER}{timestamp}\n"
                    "Missav jobs, watchlist and settings backup\n"
                    f"ids={','.join(str(item) for item in retained_ids)}"
                )
                await self.app.edit_message_caption(
                    chat_id=self.channel_id,
                    message_id=message.id,
                    caption=caption,
                )
                await self.app.pin_chat_message(
                    chat_id=self.channel_id,
                    message_id=message.id,
                    disable_notification=True,
                )
                stale_ids = previous_ids[self.retention - 1 :]
                if stale_ids:
                    try:
                        await self.app.delete_messages(self.channel_id, stale_ids)
                    except Exception:
                        log.exception("Could not prune old Telegram backup messages")
                log.info(
                    "Uploaded and pinned Telegram backup message_id=%s retained=%s",
                    message.id,
                    len(retained_ids),
                )
                await asyncio.to_thread(self._prune_local_archives)
                return True
            except Exception:
                log.exception("Telegram database backup failed; local SQLite remains untouched")
                return False
            finally:
                if archive_path is not None:
                    archive_path.unlink(missing_ok=True)

    def _prune_local_archives(self) -> None:
        archives = sorted(
            self.backup_dir.glob(f"{BACKUP_PREFIX}*.zip"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for old in archives[self.retention:]:
            old.unlink(missing_ok=True)

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                await self.backup_now()

    def stop(self) -> None:
        self._stop.set()
