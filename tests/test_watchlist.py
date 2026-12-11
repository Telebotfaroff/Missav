
from missav.core.job_store import JobStore


def test_watchlist_persists_and_is_owner_scoped(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    store = JobStore(path)
    watch, created = store.add_watch(
        site="neporn",
        url="https://neporn.com/models/example/",
        owner_id=123,
    )
    assert created is True
    assert watch.cursor_url is None
    assert len(store.list_watches(owner_id=123)) == 1
    assert store.list_watches(owner_id=456) == []

    restarted = JobStore(path)
    saved = restarted.list_watches(owner_id=123)[0]
    assert saved.id == watch.id
    assert saved.url == watch.url
    assert restarted.remove_watch(watch.id, owner_id=123) is True
    assert restarted.list_watches(owner_id=123) == []


def test_automation_setting_and_due_watch_cursor(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    watch, _ = store.add_watch(
        site="1porn",
        url="https://www.1porn.tv/channels/example/",
        owner_id=321,
    )
    assert store.automation_enabled() is False
    store.set_automation_enabled(True)
    assert store.automation_enabled() is True

    due = store.due_watches(interval_seconds=900)
    assert [item.id for item in due] == [watch.id]

    cursor = "https://www.1porn.tv/channels/example/?page=3"
    store.mark_watch_scanned(watch.id, cursor_url=cursor)
    saved = store.list_watches(owner_id=321)[0]
    assert saved.cursor_url == cursor
    assert saved.last_scanned_at is not None
    assert store.due_watches(interval_seconds=900) == []
