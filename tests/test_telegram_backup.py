import json
import sqlite3
import zipfile

import pytest

from missav.core.job_store import JobStore
from missav.core.telegram_backup import create_backup_archive, restore_backup_archive


def test_backup_archive_restores_sqlite_queue_watchlist_and_preferences(tmp_path):
    database = tmp_path / "jobs.sqlite3"
    settings = tmp_path / "bot-settings.json"
    backup_dir = tmp_path / "backups"
    store = JobStore(database)
    store.enqueue(
        kind="download",
        source="neporn",
        dedupe_key="neporn:video-1",
        payload={"chat_id": 123},
    )
    watch, _ = store.add_watch(
        site="neporn",
        url="https://neporn.com/models/example/",
        owner_id=123,
    )
    store.mark_watch_videos_seen(watch.id, ["already-seen"])
    store.complete_watch_baseline(watch.id)
    settings.write_text(json.dumps({"123": {"search_site": "neporn"}}), encoding="utf-8")

    archive = create_backup_archive(database, settings, backup_dir)

    # Mutate both local files after the snapshot.
    store.enqueue(
        kind="download",
        source="1porn",
        dedupe_key="1porn:later-video",
        payload={"chat_id": 123},
    )
    settings.write_text(json.dumps({"123": {"search_site": "1porn"}}), encoding="utf-8")

    restored = restore_backup_archive(archive, database, settings)

    assert restored["settings_restored"] is True
    assert len(store.list_jobs()) == 1
    saved_watch = store.list_watches(owner_id=123)[0]
    assert saved_watch.baseline_complete is True
    assert json.loads(settings.read_text(encoding="utf-8"))["123"]["search_site"] == "neporn"


def test_restore_rejects_corrupt_backup_without_changing_local_state(tmp_path):
    database = tmp_path / "jobs.sqlite3"
    settings = tmp_path / "bot-settings.json"
    store = JobStore(database)
    store.enqueue(
        kind="download",
        source="neporn",
        dedupe_key="keep-this",
        payload={},
    )
    archive = create_backup_archive(database, settings, tmp_path / "backups")

    broken = tmp_path / "broken.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(broken, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "jobs.sqlite3":
                data = data + b"corruption"
            target.writestr(name, data)

    with pytest.raises(ValueError, match="checksum"):
        restore_backup_archive(broken, database, settings)

    assert [job.dedupe_key for job in store.list_jobs()] == ["keep-this"]
