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
    with sqlite3.connect(source_path, timeout=30) as source:
        with sqlite3.connect(target_path, timeout=30) as target:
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
        with sqlite3.connect(snapshot) as connection:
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

    async def restore_latest(self) -> bool:
        """Restore the backup referenced by the channel's pinned message."""
        try:
            chat = await self.app.get_chat(self.channel_id)
            message = getattr(chat, "pinned_message", None)
            if message is None:
                log.info("No pinned Missav backup found in Telegram storage channel")
                return False
            caption = getattr(message, "caption", None) or ""
            if not caption.startswith(BACKUP_MARKER) or getattr(message, "document", None) is None:
                log.warning("Pinned Telegram storage message is not a Missav database backup")
                return False

            self.backup_dir.mkdir(parents=True, exist_ok=True)
            downloaded = await self.app.download_media(
                message,
                file_name=str(self.backup_dir / f"restore-{message.id}.zip"),
            )
            if not downloaded:
                raise RuntimeError("Telegram returned no path for the pinned backup download")
            result = await asyncio.to_thread(
                restore_backup_archive,
                downloaded,
                self.database_path,
                self.settings_path,
            )
            log.info(
                "Restored Telegram backup created_at=%s settings=%s",
                result["created_at"],
                result["settings_restored"],
            )
            return True
        except Exception:
            log.exception("Could not restore Telegram database backup; keeping local state")
            return False

    async def backup_now(self) -> bool:
        async with self._lock:
            archive_path: Path | None = None
            try:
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
                    caption=f"{BACKUP_MARKER}{timestamp}\nMissav jobs, watchlist and settings backup",
                    disable_notification=True,
                )
                await self.app.pin_chat_message(
                    chat_id=self.channel_id,
                    message_id=message.id,
                    disable_notification=True,
                )
                log.info("Uploaded and pinned Telegram backup message_id=%s", message.id)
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
