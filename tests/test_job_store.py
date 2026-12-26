from missav.core.job_store import JobStore


def test_enqueue_deduplicates_active_and_completed_jobs(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    first, created = store.enqueue(
        kind="download",
        source="https://neporn.com/video/abc",
        dedupe_key="neporn:abc",
        payload={"site": "neporn"},
    )
    duplicate, duplicate_created = store.enqueue(
        kind="download",
        source="https://neporn.com/video/abc",
        dedupe_key="neporn:abc",
    )

    assert created is True
    assert duplicate_created is False
    assert duplicate.id == first.id
    assert duplicate.payload == {"site": "neporn"}

    store.set_status(first.id, "running")
    store.set_status(first.id, "completed")
    completed, completed_created = store.enqueue(
        kind="download",
        source="https://neporn.com/video/abc",
        dedupe_key="neporn:abc",
    )
    assert completed_created is False
    assert completed.status == "completed"


def test_claim_next_uses_priority_and_tracks_attempts(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    low, _ = store.enqueue(kind="download", source="low", dedupe_key="low", priority=1)
    high, _ = store.enqueue(kind="download", source="high", dedupe_key="high", priority=10)

    claimed = store.claim_next()

    assert claimed is not None
    assert claimed.id == high.id
    assert claimed.status == "running"
    assert claimed.attempts == 1
    assert store.get(low.id).status == "queued"
    assert store.claim_next().id == low.id
    assert store.claim_next() is None


def test_recover_running_jobs_after_restart(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    store = JobStore(path)
    job, _ = store.enqueue(kind="download", source="url", dedupe_key="video:1")
    store.claim_next()

    restarted_store = JobStore(path)
    assert restarted_store.recover_running() == 1
    recovered = restarted_store.get(job.id)
    assert recovered.status == "queued"
    assert recovered.attempts == 1
    assert "Recovered" in recovered.last_error


def test_failed_job_can_be_retried_until_attempt_limit(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    job, _ = store.enqueue(
        kind="download", source="url", dedupe_key="video:2", max_attempts=1
    )
    store.claim_next()
    store.set_status(job.id, "failed", error="temporary network error")

    import pytest

    with pytest.raises(ValueError, match="max_attempts"):
        store.retry_failed(job.id)


def test_failed_job_can_be_requeued_and_deduped_again(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    job, _ = store.enqueue(kind="download", source="url", dedupe_key="video:3")
    store.claim_next()
    store.set_status(job.id, "failed", error="network")
    retried = store.retry_failed(job.id)

    assert retried.status == "queued"
    assert retried.last_error is None
    same, created = store.enqueue(kind="download", source="url", dedupe_key="video:3")
    assert created is False
    assert same.id == job.id


def test_counts_and_missing_jobs(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    job, _ = store.enqueue(kind="scan", source="page", dedupe_key="page:1")

    assert store.counts()["queued"] == 1
    assert store.counts()["running"] == 0
    assert store.get(job.id) is not None
    assert store.get(999) is None



def test_enqueue_deduplicates_only_explicit_shared_media_identity(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    first, created = store.enqueue(
        kind="download",
        source="https://source-a.example/media/one",
        dedupe_key="source-a:one",
        content_key="media:shared-fingerprint",
        payload={"site": "source-a"},
    )
    duplicate, duplicate_created = store.enqueue(
        kind="download",
        source="https://source-b.example/watch/two",
        dedupe_key="source-b:two",
        content_key="media:shared-fingerprint",
        payload={"site": "source-b"},
    )

    assert created is True
    assert duplicate_created is False
    assert duplicate.id == first.id
    assert duplicate.payload == {"site": "source-a"}


def test_uncoded_videos_keep_site_scoped_deduplication(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    first, created = store.enqueue(
        kind="download",
        source="neporn-url",
        dedupe_key="neporn:123",
    )
    second, second_created = store.enqueue(
        kind="download",
        source="1porn-url",
        dedupe_key="1porn:123",
    )

    assert created is True
    assert second_created is True
    assert second.id != first.id


def test_migration_clears_legacy_catalogue_keys_without_changing_jobs(tmp_path):
    import json
    import sqlite3

    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                content_key TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'queued',
                priority INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_error TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO jobs (
                kind, source, dedupe_key, content_key, payload_json, status,
                priority, attempts, max_attempts, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'completed', 0, 1, 3, '2026-01-01', '2026-01-01')
            """,
            (
                "download_upload",
                "https://source-a.example/media/old",
                "source-a:old",
                "jav:ABP00123",
                json.dumps({"video": {"title": "Sample ABP-00123"}}),
            ),
        )

    store = JobStore(path)
    with sqlite3.connect(path) as connection:
        row = connection.execute(
            "SELECT content_key, status, dedupe_key FROM jobs WHERE id=1"
        ).fetchone()

    assert row == (None, "completed", "source-a:old")
    _new_job, created = store.enqueue(
        kind="download",
        source="https://source-b.example/media/new",
        dedupe_key="source-b:new",
    )
    assert created is True



def test_migration_adds_generic_content_key_without_guessing_from_old_titles(tmp_path):
    import json
    import sqlite3

    path = tmp_path / "pre_identity.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'queued',
                priority INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_error TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO jobs (
                kind, source, dedupe_key, payload_json, status,
                priority, attempts, max_attempts, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'completed', 0, 1, 3, '2026-01-01', '2026-01-01')
            """,
            (
                "download_upload",
                "https://source-a.example/media/old",
                "source-a:old",
                json.dumps({"video": {"title": "Unrelated ABP-00123 title"}}),
            ),
        )

    JobStore(path)
    with sqlite3.connect(path) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
        content_key = connection.execute(
            "SELECT content_key FROM jobs WHERE id=1"
        ).fetchone()[0]

    assert "content_key" in columns
    assert content_key is None



def test_cancel_active_jobs_cancels_queued_and_running_but_keeps_history(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    queued, _ = store.enqueue(kind="download", source="queued", dedupe_key="queued")
    running, _ = store.enqueue(kind="download", source="running", dedupe_key="running")
    completed, _ = store.enqueue(kind="download", source="completed", dedupe_key="completed")
    assert store.claim_next().id == queued.id
    assert store.claim_next().id == running.id
    store.set_status(completed.id, "completed")

    cancelled_count = store.cancel_active_jobs()

    assert cancelled_count == 2
    assert store.get(queued.id).status == "cancelled"
    assert store.get(running.id).status == "cancelled"
    assert store.get(queued.id).last_error == "Cancelled by /cancelall"
    assert store.get(completed.id).status == "completed"
    assert store.counts()["queued"] == 0
    assert store.counts()["running"] == 0
    assert store.counts()["cancelled"] == 2


def test_cancel_active_jobs_is_idempotent(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    store.enqueue(kind="download", source="queued", dedupe_key="queued")

    assert store.cancel_active_jobs() == 1
    assert store.cancel_active_jobs() == 0


def test_paused_running_job_returns_to_queue_without_consuming_attempt(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    job, _ = store.enqueue(kind="download", source="url", dedupe_key="paused:1")
    claimed = store.claim_next()
    assert claimed.attempts == 1

    requeued = store.requeue_paused(job.id)

    assert requeued.status == "queued"
    assert requeued.attempts == 0
    assert requeued.last_error == "Paused from dashboard"
