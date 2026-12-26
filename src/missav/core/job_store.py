"""Persistent SQLite job queue used by manual and automatic workflows.

The store is intentionally synchronous: each operation is a short SQLite
transaction and does not hold a connection open between calls.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ACTIVE_STATUSES = ("queued", "running")
VALID_STATUSES = frozenset({"queued", "running", "completed", "failed", "cancelled"})


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class Job:
    id: int
    kind: str
    source: str
    dedupe_key: str
    payload: dict[str, Any]
    status: str
    priority: int
    attempts: int
    max_attempts: int
    created_at: str
    updated_at: str
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class WatchSource:
    id: int
    site: str
    url: str
    owner_id: int
    created_at: str
    last_scanned_at: str | None
    cursor_url: str | None = None
    baseline_complete: bool = False


class JobStore:
    """Durable queue, saved-page watchlist, and automation settings."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=30,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    source TEXT NOT NULL,
                    dedupe_key TEXT NOT NULL,
                    content_key TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued','running','completed','failed','cancelled')),
                    priority INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_queue
                    ON jobs(status, priority DESC, id ASC);
                CREATE INDEX IF NOT EXISTS idx_jobs_dedupe
                    ON jobs(dedupe_key, id DESC);
                CREATE TABLE IF NOT EXISTS watch_sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site TEXT NOT NULL,
                    url TEXT NOT NULL UNIQUE,
                    owner_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    last_scanned_at TEXT,
                    cursor_url TEXT,
                    baseline_complete INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_watch_sources_owner
                    ON watch_sources(owner_id, id);
                CREATE TABLE IF NOT EXISTS automation_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            job_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(jobs)")
            }
            if "content_key" not in job_columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN content_key TEXT")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_content_key "
                "ON jobs(content_key, id DESC)"
            )
            # Remove keys produced by the former catalogue-code heuristic.
            # Preserve all jobs, statuses, payloads and source-scoped dedupe keys.
            connection.execute(
                "UPDATE jobs SET content_key = NULL WHERE content_key LIKE 'jav:%'"
            )

            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(watch_sources)")
            }
            if "cursor_url" not in columns:
                connection.execute("ALTER TABLE watch_sources ADD COLUMN cursor_url TEXT")
            if "baseline_complete" not in columns:
                connection.execute(
                    "ALTER TABLE watch_sources ADD COLUMN baseline_complete INTEGER NOT NULL DEFAULT 0"
                )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS watch_seen_videos (
                    watch_id INTEGER NOT NULL REFERENCES watch_sources(id) ON DELETE CASCADE,
                    video_key TEXT NOT NULL,
                    seen_at TEXT NOT NULL,
                    PRIMARY KEY(watch_id, video_key)
                )
                """
            )

    @staticmethod
    def _to_job(row: sqlite3.Row | None) -> Job | None:
        if row is None:
            return None
        return Job(
            id=row["id"],
            kind=row["kind"],
            source=row["source"],
            dedupe_key=row["dedupe_key"],
            payload=json.loads(row["payload_json"]),
            status=row["status"],
            priority=row["priority"],
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_error=row["last_error"],
        )

    def enqueue(
        self,
        *,
        kind: str,
        source: str,
        dedupe_key: str,
        content_key: str | None = None,
        payload: dict[str, Any] | None = None,
        priority: int = 0,
        max_attempts: int = 3,
    ) -> tuple[Job, bool]:
        """Return (job, created). Completed or active duplicates are not re-added."""
        if not kind.strip() or not source.strip() or not dedupe_key.strip():
            raise ValueError("kind, source, and dedupe_key must be non-empty")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        encoded_payload = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        now = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT * FROM jobs
                WHERE (dedupe_key = ? OR (? IS NOT NULL AND content_key = ?))
                  AND status IN ('queued','running','completed')
                ORDER BY id DESC LIMIT 1
                """,
                (dedupe_key, content_key, content_key),
            ).fetchone()
            if existing is not None:
                connection.commit()
                job = self._to_job(existing)
                assert job is not None
                return job, False
            cursor = connection.execute(
                """
                INSERT INTO jobs (
                    kind, source, dedupe_key, content_key, payload_json, status, priority,
                    attempts, max_attempts, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, 0, ?, ?, ?)
                """,
                (
                    kind,
                    source,
                    dedupe_key,
                    content_key,
                    encoded_payload,
                    int(priority),
                    max_attempts,
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM jobs WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            connection.commit()
        job = self._to_job(row)
        assert job is not None
        return job, True

    def claim_next(self) -> Job | None:
        """Atomically claim the highest-priority queued job."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT id FROM jobs WHERE status = 'queued' "
                "ORDER BY priority DESC, id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            job_id = int(row["id"])
            now = _now()
            connection.execute(
                "UPDATE jobs SET status='running', attempts=attempts+1, updated_at=? "
                "WHERE id=? AND status='queued'",
                (now, job_id),
            )
            claimed = connection.execute(
                "SELECT * FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            connection.commit()
        return self._to_job(claimed)

    def set_status(
        self,
        job_id: int,
        status: str,
        *,
        error: str | None = None,
    ) -> Job:
        if status not in VALID_STATUSES:
            raise ValueError(f"Unsupported job status: {status}")
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "UPDATE jobs SET status=?, last_error=?, updated_at=? WHERE id=?",
                (status, error, _now(), job_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"Job {job_id} does not exist")
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        job = self._to_job(row)
        assert job is not None
        return job

    def requeue_paused(self, job_id: int) -> Job:
        """Return a paused running job to the queue without consuming an attempt."""
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status='queued', attempts=MAX(0, attempts-1),
                    last_error='Paused from dashboard', updated_at=?
                WHERE id=? AND status='running'
                """,
                (_now(), job_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"Job {job_id} is no longer running")
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        job = self._to_job(row)
        assert job is not None
        return job

    def retry_failed(self, job_id: int) -> Job:
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs SET status='queued', last_error=NULL, updated_at=?
                WHERE id=? AND status='failed' AND attempts < max_attempts
                """,
                (_now(), job_id),
            )
            if cursor.rowcount != 1:
                row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Job {job_id} does not exist")
                raise ValueError("Job is not retryable or has reached max_attempts")
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        job = self._to_job(row)
        assert job is not None
        return job

    def cancel_active_jobs(self) -> int:
        """Atomically cancel every queued or running job and return the count."""
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status='cancelled', last_error='Cancelled by /cancelall', updated_at=?
                WHERE status IN ('queued', 'running')
                """,
                (_now(),),
            )
            return cursor.rowcount

    def recover_running(self) -> int:
        """Requeue jobs left running by a stopped or disconnected process."""
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status='queued', updated_at=?,
                    last_error=COALESCE(last_error, 'Recovered after worker restart')
                WHERE status='running'
                """,
                (_now(),),
            )
            return cursor.rowcount

    def get(self, job_id: int) -> Job | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._to_job(row)

    def list_jobs(self, *, status: str | None = None, limit: int = 50) -> list[Job]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if status is not None and status not in VALID_STATUSES:
            raise ValueError(f"Unsupported job status: {status}")
        with closing(self._connect()) as connection:
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM jobs WHERE status=? ORDER BY priority DESC, id ASC LIMIT ?",
                    (status, limit),
                ).fetchall()
        return [job for row in rows if (job := self._to_job(row)) is not None]

    def counts(self) -> dict[str, int]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS total FROM jobs GROUP BY status"
            ).fetchall()
        result = {status: 0 for status in VALID_STATUSES}
        result.update({row["status"]: int(row["total"]) for row in rows})
        return result

    def add_watch(self, *, site: str, url: str, owner_id: int) -> tuple[WatchSource, bool]:
        now = _now()
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO watch_sources(site,url,owner_id,created_at) VALUES(?,?,?,?)",
                (site, url, owner_id, now),
            )
            row = connection.execute("SELECT * FROM watch_sources WHERE url=?", (url,)).fetchone()
        assert row is not None
        return WatchSource(
            id=row["id"], site=row["site"], url=row["url"],
            owner_id=row["owner_id"], created_at=row["created_at"],
            last_scanned_at=row["last_scanned_at"], cursor_url=row["cursor_url"], baseline_complete=bool(row["baseline_complete"]),
        ), cursor.rowcount == 1

    def list_watches(self, *, owner_id: int | None = None, limit: int = 100) -> list[WatchSource]:
        with closing(self._connect()) as connection:
            if owner_id is None:
                rows = connection.execute(
                    "SELECT * FROM watch_sources ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM watch_sources WHERE owner_id=? ORDER BY id DESC LIMIT ?",
                    (owner_id, limit),
                ).fetchall()
        return [
            WatchSource(
                id=row["id"], site=row["site"], url=row["url"],
                owner_id=row["owner_id"], created_at=row["created_at"],
                last_scanned_at=row["last_scanned_at"], cursor_url=row["cursor_url"],
                baseline_complete=bool(row["baseline_complete"]),
            )
            for row in rows
        ]

    def remove_watch(self, watch_id: int, *, owner_id: int | None = None) -> bool:
        with closing(self._connect()) as connection:
            if owner_id is None:
                cursor = connection.execute("DELETE FROM watch_sources WHERE id=?", (watch_id,))
            else:
                cursor = connection.execute(
                    "DELETE FROM watch_sources WHERE id=? AND owner_id=?", (watch_id, owner_id)
                )
        return cursor.rowcount == 1

    def mark_watch_scanned(self, watch_id: int, *, cursor_url: str | None = None) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE watch_sources SET last_scanned_at=?, cursor_url=? WHERE id=?",
                (_now(), cursor_url, watch_id),
            )

    def set_automation_enabled(self, enabled: bool) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO automation_settings(key,value) VALUES('auto_scan',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("1" if enabled else "0",),
            )

    def automation_enabled(self) -> bool:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM automation_settings WHERE key='auto_scan'"
            ).fetchone()
        return bool(row and row["value"] == "1")

    def due_watches(
        self,
        *,
        interval_seconds: int,
        baseline_interval_seconds: int = 60,
        limit: int = 50,
    ) -> list[WatchSource]:
        from datetime import timedelta

        now = datetime.now(UTC)
        cutoff = (now - timedelta(seconds=interval_seconds)).isoformat(timespec="seconds")
        baseline_cutoff = (
            now - timedelta(seconds=baseline_interval_seconds)
        ).isoformat(timespec="seconds")
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT * FROM watch_sources
                WHERE last_scanned_at IS NULL
                   OR (baseline_complete=0 AND last_scanned_at<=?)
                   OR (baseline_complete=1 AND last_scanned_at<=?)
                ORDER BY COALESCE(last_scanned_at,'') ASC, id ASC LIMIT ?
                """,
                (baseline_cutoff, cutoff, limit),
            ).fetchall()
        return [
            WatchSource(
                id=row["id"], site=row["site"], url=row["url"],
                owner_id=row["owner_id"], created_at=row["created_at"],
                last_scanned_at=row["last_scanned_at"], cursor_url=row["cursor_url"],
            )
            for row in rows
        ]

    def is_watch_video_seen(self, watch_id: int, video_key: str) -> bool:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT 1 FROM watch_seen_videos WHERE watch_id = ? AND video_key = ?",
                (watch_id, video_key),
            ).fetchone()
        return row is not None

    def mark_watch_video_seen(self, watch_id: int, video_key: str) -> bool:
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO watch_seen_videos(watch_id,video_key,seen_at) VALUES(?,?,?)",
                (watch_id, video_key, _now()),
            )
        return cursor.rowcount == 1

    def mark_watch_videos_seen(self, watch_id: int, video_keys: list[str]) -> int:
        if not video_keys:
            return 0
        now = _now()
        with closing(self._connect()) as connection:
            before = connection.total_changes
            connection.executemany(
                "INSERT OR IGNORE INTO watch_seen_videos(watch_id,video_key,seen_at) VALUES(?,?,?)",
                [(watch_id, key, now) for key in set(video_keys)],
            )
            return connection.total_changes - before

    def complete_watch_baseline(self, watch_id: int) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE watch_sources SET baseline_complete=1 WHERE id=?", (watch_id,)
            )

