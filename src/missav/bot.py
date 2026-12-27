"""Telegram bot interface powered by WZGram (Pyrogram-compatible API)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import shutil
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag
from wzgram import Client, filters
from wzgram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup

from missav.core.dedupe import media_identity_key
from missav.core.filenext import FileNextUploader
from missav.core.http import HttpClient
from missav.core.job_store import Job, JobStore
from missav.core.model_discovery import extract_model_profiles
from missav.core.models import SearchPage, Video, VideoQuality
from missav.core.registry import SiteRegistry
from missav.core.telegram_backup import TelegramBackupManager
from missav.dashboard import DashboardHost
from missav.sites.neporn.adapter import NepornAdapter
from missav.sites.oneporn.adapter import OnePornAdapter

log = logging.getLogger(__name__)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


class MediaBot:
    def __init__(
        self,
        *,
        bot_token: str,
        api_id: int,
        api_hash: str,
        owner_ids: tuple[int, ...] = (),
        upload_chat_id: int | str | None = None,
        backup_chat_id: int | str | None = None,
        download_dir: str = "downloads",
    ) -> None:
        self.http = HttpClient(timeout=35, max_connections=48)
        self.registry = SiteRegistry()
        self.registry.register(NepornAdapter(self.http))
        self.registry.register(OnePornAdapter(self.http))
        self._bot_token = bot_token
        self._api_id = api_id
        self._api_hash = api_hash
        self._telegram_upload_lock = asyncio.Lock()
        self.owner_ids = set(owner_ids)
        self._owner_ids_ordered = tuple(owner_ids)
        self.upload_chat_id = upload_chat_id
        self.upload_destination = os.getenv("DEFAULT_UPLOAD_DESTINATION", "telegram").strip().lower()
        if self.upload_destination not in {"telegram", "filenext", "both"}:
            self.upload_destination = "telegram"
        self.filenext_chat_id: int | str | None = os.getenv("FILENEXT_CHAT_ID", "").strip() or None
        self.filenext_uploader = FileNextUploader()
        self.download_dir = Path(download_dir)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self._videos: dict[str, Video] = {}
        self._pages: dict[str, SearchPage] = {}
        self._batch_qualities: dict[str, tuple[str, ...]] = {}
        self._batch_limits: dict[str, int | None] = {}
        self._pending_batch_counts: dict[int, str] = {}
        self._pending_searches: dict[str, tuple[int, str]] = {}
        self._dashboard_videos: dict[str, Video] = {}
        self.job_store = JobStore(self.download_dir / "jobs.sqlite3")
        self._telegram_notification_lock = asyncio.Lock()
        self._telegram_notification_last = 0.0
        self._telegram_notification_blocked_until = 0.0
        self._queue_dashboards: dict[str, dict] = {}
        self._queue_dashboard_task: asyncio.Task | None = None
        self._queue_wakeup = asyncio.Event()
        self._queue_claim_lock = asyncio.Lock()
        self._batch_runs: dict[str, dict] = {}
        self._scanner_wakeup = asyncio.Event()
        self._queue_worker_task: asyncio.Task | None = None
        self._active_job_id: int | None = None
        self._cancel_current_job = False
        # Prevent queued jobs from restarting automatically after a process restart.
        self._dashboard_paused = True
        self._dashboard_pause_job_ids: set[int] = set()
        self._dashboard_cancel_job_ids: set[int] = set()
        self._job_tasks: dict[int, asyncio.Task] = {}
        self._queue_worker_shutdown = False
        self._scanner_task: asyncio.Task | None = None
        self._backup_task: asyncio.Task | None = None
        self._model_run_task: asyncio.Task | None = None
        self._model_run_stop = asyncio.Event()
        self._settings_path = self.download_dir / "bot-settings.json"
        self._user_settings = self._load_user_settings()
        self._load_global_delivery_settings()
        self.progress_notifications = (
            self._user_settings.get("__global__", {}).get("progress_notifications", "1") != "0"
        )
        self._pending_upload_channel: set[int] = set()
        self._pending_filenext_channel: set[int] = set()
        self._pending_filenext_key: set[int] = set()
        self.backup_manager = (
            TelegramBackupManager(
                app=None,
                channel_id=backup_chat_id,
                database_path=self.job_store.database_path,
                settings_path=self._settings_path,
                backup_dir=self.download_dir / "telegram-backups",
                interval_seconds=600,
                retention=10,
            )
            if backup_chat_id is not None
            else None
        )
        self.app = Client(
            "missav-bot",
            api_id=api_id,
            api_hash=api_hash,
            bot_token=bot_token,
            workers=16,
        )
        self._install_telegram_notification_guard()
        self._dashboard_activity = "Waiting for the first queue job."
        self._dashboard_url_announced = False
        self._dashboard_last_url: str | None = None
        self._dashboard_current_url: str | None = None
        self.dashboard_host = DashboardHost(
            port=max(1024, int(os.getenv("DASHBOARD_PORT", "8765"))),
            status_provider=self._dashboard_status_snapshot,
            on_public_url=self._announce_dashboard_url,
            action_provider=self._dashboard_action,
        )
        if self.backup_manager is not None:
            self.backup_manager.app = self.app
        self._register_handlers()

    def _dashboard_status_snapshot(self) -> dict:
        counts = self.job_store.counts()
        jobs = self.job_store.list_jobs(limit=50)
        try:
            disk = shutil.disk_usage(self.download_dir)
            disk_info = {"total": disk.total, "used": disk.used, "free": disk.free}
        except OSError:
            disk_info = {"total": 0, "used": 0, "free": 0}
        memory_info = {}
        try:
            for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
                if line.startswith(("VmRSS:", "VmHWM:")):
                    key, value = line.split(":", 1)
                    memory_info[key] = value.strip()
        except OSError:
            pass
        return {
            "counts": {
                "Queued": counts.get("queued", 0),
                "Running": counts.get("running", 0),
                "Completed": counts.get("completed", 0),
                "Failed": counts.get("failed", 0),
                "Cancelled": counts.get("cancelled", 0),
            },
            "activity": self._dashboard_activity,
            "paused": self._dashboard_paused,
            "jobs": [
                {"id": job.id, "status": job.status, "source": job.source[:180], "updated_at": job.updated_at,
                 "attempts": job.attempts, "last_error": job.last_error}
                for job in jobs
            ],
            "control": {
                "upload_destination": self.upload_destination,
                "telegram_channel": str(self.upload_chat_id or ""),
                "filenext_channel": str(self.filenext_chat_id or ""),
                "filenext_configured": self.filenext_uploader.configured(),
                "progress_notifications": bool(self.progress_notifications),
                "automation_enabled": self.job_store.automation_enabled(),
                "watches": [
                    {"id": w.id, "site": w.site, "url": w.url, "last_scanned_at": w.last_scanned_at,
                     "owner_id": w.owner_id}
                    for w in self.job_store.list_watches(limit=100)
                ],
                "search_site": self._default_search_site(self._owner_ids_ordered[0]) if self._owner_ids_ordered else "both",
                "owners": list(self._owner_ids_ordered),
                "model_run": ("running" if self._model_run_task and not self._model_run_task.done() else "stopped"),
                "dashboard_url": self._dashboard_current_url,
                "backup_enabled": self.backup_manager is not None,
                "backup_files": len(list((self.download_dir / "telegram-backups").glob("*")))
                    if (self.download_dir / "telegram-backups").exists() else 0,
                "disk": disk_info,
                "memory": memory_info,
            },
        }

    async def _dashboard_action(self, path: str, body: bytes) -> dict:
        try:
            data = json.loads(body or b"{}") if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Enter valid JSON.") from exc
        if not isinstance(data, dict):
            raise TypeError("Request body must be an object.")
        if path == "/api/settings/upload":
            destination = str(data.get("destination", self.upload_destination)).lower()
            telegram = str(data.get("telegram_channel", "")).strip()
            filenext_channel = str(data.get("filenext_channel", "")).strip()
            if telegram:
                self._set_upload_chat_id(int(telegram) if telegram.lstrip("-").isdigit() else telegram)
            if filenext_channel:
                self._set_filenext_chat_id(int(filenext_channel) if filenext_channel.lstrip("-").isdigit() else filenext_channel)
            if data.get("clear_filenext_key"):
                self._set_filenext_api_key(None)
            elif str(data.get("filenext_api_key", "")).strip():
                self._set_filenext_api_key(str(data["filenext_api_key"]).strip())
            self._set_upload_destination(destination)
            if "progress_notifications" in data:
                self._set_progress_notifications(bool(data["progress_notifications"]))
            return {"message": "Upload settings saved. API key remains hidden."}
        if path == "/api/settings/site":
            site = str(data.get("site", "both")).lower()
            user_id = self._owner_ids_ordered[0] if self._owner_ids_ordered else 0
            self._set_default_search_site(user_id, site)
            return {"message": f"Default search site set to {self._site_label(site)}."}
        if path == "/api/settings/automation":
            enabled = bool(data.get("enabled"))
            await asyncio.to_thread(self.job_store.set_automation_enabled, enabled)
            if enabled:
                self._scanner_wakeup.set()
            return {"message": f"Automatic scanning {'enabled' if enabled else 'disabled'}."}
        if path == "/api/watch/add":
            url = str(data.get("url", "")).strip()
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            site = "neporn" if host == "neporn.com" else "1porn" if host in {"1porn.tv", "www.1porn.tv"} else None
            if parsed.scheme != "https" or site is None:
                raise ValueError("Only HTTPS Neporn and 1PORN listing URLs can be watched.")
            page = await self.registry.get(site).list_page(url)
            if not page.items:
                raise ValueError("No videos found on that listing page.")
            owner_id = self._owner_ids_ordered[0] if self._owner_ids_ordered else 0
            watch, created = await asyncio.to_thread(self.job_store.add_watch, site=site, url=url, owner_id=owner_id)
            self._scanner_wakeup.set()
            return {"message": f"{'Saved' if created else 'Already watching'} page #{watch.id}."}
        match = re.fullmatch(r"/api/watch/(\d+)/remove", path)
        if match:
            removed = await asyncio.to_thread(self.job_store.remove_watch, int(match.group(1)))
            if not removed:
                raise ValueError("Watch source not found.")
            return {"message": f"Watch source #{match.group(1)} removed."}
        if path == "/api/model/start":
            site = str(data.get("site", "")).lower()
            if site not in {"neporn", "1porn"}:
                raise ValueError("Choose Neporn or 1PORN.")
            if not self._has_delivery_destination():
                raise ValueError("Configure a working upload destination first.")
            if self._model_run_task and not self._model_run_task.done():
                raise ValueError("A random-model run is already active.")
            self._model_run_stop.clear()
            dashboard_message = type("DashboardMessage", (), {
                "chat": type("DashboardChat", (), {"id": self._dashboard_chat_id()})()
            })()
            self._model_run_task = asyncio.create_task(
                self._run_random_models(dashboard_message, site),
                name=f"missav-dashboard-random-models-{site}",
            )
            self._model_run_task.add_done_callback(self._consume_model_task_result)
            return {"message": f"{site.upper()} random-model run started."}
        if path == "/api/model/stop":
            if not self._model_run_task or self._model_run_task.done():
                raise ValueError("No random-model run is active.")
            self._model_run_stop.set()
            return {"message": "Stop requested. The current model will finish before stopping."}
        if path == "/api/control/cancel-all":
            await asyncio.to_thread(self.job_store.set_automation_enabled, False)
            if self._model_run_task and not self._model_run_task.done():
                self._model_run_task.cancel()
                await asyncio.gather(self._model_run_task, return_exceptions=True)
            cancelled = await asyncio.to_thread(self.job_store.cancel_active_jobs)
            active_id = self._active_job_id
            if active_id is not None and self._queue_worker_task and not self._queue_worker_task.done():
                self._cancel_current_job = True
                self._queue_worker_task.cancel()
                await asyncio.sleep(0)
            self._queue_wakeup.set()
            self._dashboard_activity = f"Global cancellation from dashboard. Jobs cancelled: {cancelled}."
            return {"message": f"Global cancellation requested. {cancelled} active/queued jobs cancelled; automation disabled."}
        if path == "/api/backup/create":
            if self.backup_manager is None:
                raise ValueError("Telegram backup is not configured. Set BACKUP_CHAT_ID and restart.")
            ok = await self.backup_manager.backup_now()
            if not ok:
                raise RuntimeError("Backup failed. Check the bot log for the backup error.")
            return {"message": "Backup created, uploaded and pinned in the Telegram backup channel."}
        if path == "/api/submit":
            try:
                data = json.loads(body or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError("Enter a valid message.") from exc
            text = str(data.get("text", "")).strip() if isinstance(data, dict) else ""
            if not text or len(text) > 2000:
                raise ValueError("Enter a message (maximum 2,000 characters).")
            return await self._dashboard_submit(text)
        match = re.fullmatch(r"/api/video/([a-f0-9]{16,32})", path)
        if match:
            video = self._dashboard_videos.get(match.group(1))
            if video is None:
                raise ValueError("This selection expired. Submit the link or search again.")
            try:
                detail = await self.registry.get(video.site).get_video(video.url)
                if not detail.qualities:
                    raise ValueError("No downloadable quality was found for this video.")
                self._dashboard_videos[match.group(1)] = detail
                return {"type": "qualities", "token": match.group(1), "title": detail.title,
                        "site": detail.site, "qualities": [{"index": i, "label": q.label,
                        "size": q.file_size} for i, q in enumerate(detail.qualities[:8])]}
            except Exception as exc:
                log.exception("Dashboard video detail failed")
                raise ValueError(f"Could not read video details: {type(exc).__name__}: {exc}") from exc
        match = re.fullmatch(r"/api/quality/([a-f0-9]{16,32})/(\d+)", path)
        if match:
            token, raw_index = match.groups()
            video = self._dashboard_videos.get(token)
            if video is None:
                raise ValueError("This selection expired. Submit the link or search again.")
            index = int(raw_index)
            if index >= len(video.qualities) or index >= 8:
                raise ValueError("Invalid quality selection.")
            if not self._has_delivery_destination():
                raise ValueError("Configure the selected upload destination in Telegram /upload first.")
            job, created = await self._enqueue_job(video, video.qualities[index], chat_id=self._dashboard_chat_id())
            return {"type": "queued", "message": (f"Added as job #{job.id}." if created else
                    f"Already {job.status} in the queue as job #{job.id}."), "job_id": job.id,
                    "created": created}
        if body:
            raise ValueError("Request body is not supported")
        if path == "/api/control/pause":
            self._dashboard_paused = True
            tasks = []
            for job_id, task in list(self._job_tasks.items()):
                if not task.done():
                    self._dashboard_pause_job_ids.add(job_id)
                    task.cancel()
                    tasks.append(task)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._dashboard_activity = "Downloads paused from dashboard."
            return {"message": "All downloads paused."}
        if path == "/api/control/resume":
            self._dashboard_paused = False
            self._queue_wakeup.set()
            self._dashboard_activity = "Downloads resumed from dashboard."
            return {"message": "Download queue resumed."}
        match = re.fullmatch(r"/api/jobs/(\d+)/(cancel|retry)", path)
        if not match:
            raise ValueError("Unknown dashboard action")
        job_id, verb = int(match.group(1)), match.group(2)
        job = await asyncio.to_thread(self.job_store.get, job_id)
        if job is None:
            raise KeyError(f"Job #{job_id} does not exist")
        if verb == "cancel":
            if job.status == "queued":
                await asyncio.to_thread(self.job_store.set_status, job_id, "cancelled", error="Cancelled from dashboard")
            elif job.status == "running":
                task = self._job_tasks.get(job_id)
                if task is None or task.done():
                    raise ValueError("This job is finishing; refresh and try again")
                self._dashboard_cancel_job_ids.add(job_id)
                task.cancel()
            else:
                raise ValueError(f"Job #{job_id} is already {job.status}")
            self._dashboard_activity = f"Job #{job_id} stopped from dashboard."
            self._queue_wakeup.set()
            return {"message": f"Job #{job_id} stopped."}
        if job.status != "failed":
            raise ValueError("Only failed jobs can be retried")
        await asyncio.to_thread(self.job_store.retry_failed, job_id)
        self._queue_wakeup.set()
        return {"message": f"Job #{job_id} added back to the queue."}

    def _dashboard_chat_id(self) -> int | str:
        configured = os.getenv("DASHBOARD_ANNOUNCE_CHAT_ID", "").strip()
        if configured and configured.lstrip("-").isdigit():
            return int(configured)
        if self._owner_ids_ordered:
            return self._owner_ids_ordered[0]
        return self.upload_chat_id or self.filenext_chat_id or 0

    def _dashboard_video_result(self, video: Video) -> dict:
        token = uuid.uuid4().hex
        self._dashboard_videos[token] = video
        return {"token": token, "site": video.site, "title": video.title,
                "url": video.url, "thumbnail": video.thumbnail}

    async def _dashboard_submit(self, text: str) -> dict:
        """Dashboard counterpart of Telegram text input; results return as JSON."""
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            command = parts[0].split("@", 1)[0].lower()
            arg = parts[1].strip() if len(parts) == 2 else ""
            if command in {"/pause", "/cancelall"}:
                self._dashboard_paused = True
                for job_id, task in list(self._job_tasks.items()):
                    if not task.done():
                        self._dashboard_pause_job_ids.add(job_id)
                        task.cancel()
                self._dashboard_activity = "Downloads paused from dashboard command."
                return {"type": "message", "message": "Queue paused. The active transfer will stop safely."}
            if command == "/dlstop":
                if not self._model_run_task or self._model_run_task.done():
                    return {"type": "message", "message": "No random-model run is active."}
                self._model_run_stop.set()
                return {"type": "message", "message": "Stop requested. The current model will finish; no next model will start."}
            if command == "/resume":
                self._dashboard_paused = False
                self._queue_wakeup.set()
                self._dashboard_activity = "Downloads resumed from dashboard command."
                return {"type": "message", "message": "Queue resumed."}
            if command == "/queue":
                counts = self.job_store.counts()
                return {"type": "message", "message": " · ".join(f"{k}: {v}" for k, v in counts.items()) or "Queue is empty."}
            if command == "/auto":
                if arg not in {"on", "off", "status", ""}:
                    raise ValueError("Usage: /auto on, /auto off, or /auto status")
                if arg in {"on", "off"}:
                    await asyncio.to_thread(self.job_store.set_automation_enabled, arg == "on")
                    if arg == "on": self._scanner_wakeup.set()
                    enabled = arg == "on"
                else:
                    enabled = await asyncio.to_thread(self.job_store.automation_enabled)
                return {"type": "message", "message": f"Automatic scanning: {'ON' if enabled else 'OFF'}"}
            if command == "/watch":
                if not arg:
                    raise ValueError("Usage: /watch URL")
                parsed = urlparse(arg); host = (parsed.hostname or "").lower()
                site = "neporn" if host == "neporn.com" else "1porn" if host in {"1porn.tv", "www.1porn.tv"} else None
                if site is None or parsed.scheme != "https":
                    raise ValueError("Only HTTPS Neporn and 1PORN listing URLs can be watched.")
                page = await self.registry.get(site).list_page(arg)
                if not page.items: raise ValueError("No videos found on that page.")
                watch, created = await asyncio.to_thread(self.job_store.add_watch, site=site, url=arg, owner_id=int(self._dashboard_chat_id()))
                self._scanner_wakeup.set()
                return {"type": "message", "message": f"{'Saved' if created else 'Already watching'} page #{watch.id}."}
            if command == "/unwatch":
                if not arg.isdigit(): raise ValueError("Usage: /unwatch ID")
                removed = await asyncio.to_thread(self.job_store.remove_watch, int(arg), owner_id=int(self._dashboard_chat_id()))
                return {"type": "message", "message": "Saved page removed." if removed else "Watch ID not found."}
            if command in {"/help", "/commands", "/start"}:
                return {"type": "message", "message": "Commands: /queue, /pause, /resume, /auto on|off|status, /watch URL, /unwatch ID. You can also submit a search phrase or supported video/listing URL."}
            if command == "/sites":
                return {"type": "message", "message": "Supported websites: Neporn, 1PORN."}
            raise ValueError(f"Command {command} is not available from the dashboard. Use Telegram for interactive settings and model-run commands.")

        match = URL_RE.search(text)
        if match:
            url = match.group(0).rstrip("),.]")
            parsed = urlparse(url); host = (parsed.hostname or "").lower()
            site = "neporn" if host == "neporn.com" else "1porn" if host in {"1porn.tv", "www.1porn.tv"} else None
            if site is None or parsed.scheme != "https":
                raise ValueError("This website is not supported. Use an HTTPS Neporn or 1PORN URL.")
            path = parsed.path.lower()
            is_video = "/video/" in path if site == "neporn" else "/videos/" in path
            if is_video:
                token = uuid.uuid4().hex
                self._dashboard_videos[token] = Video(site, url, "Loading…", url)
                return await self._dashboard_video_details(token)
            page = await self.registry.get(site).list_page(url)
            videos = [self._dashboard_video_result(item) for item in page.items[:50]]
            return {"type": "results", "message": f"Found {len(page.items)} videos on this page.", "videos": videos}

        sites = self.registry.list_sites()
        pages = await asyncio.gather(*(self.registry.get(site).search(text) for site in sites), return_exceptions=True)
        videos = []
        errors = []
        for site, page in zip(sites, pages):
            if isinstance(page, Exception): errors.append(f"{site}: {type(page).__name__}: {page}")
            else: videos.extend(page.items)
        if not videos:
            detail = " No results found." if not errors else " " + "; ".join(errors)
            return {"type": "message", "message": "No search results." + detail}
        return {"type": "results", "message": f"Found {len(videos)} result(s). Select a video to load qualities.",
                "videos": [self._dashboard_video_result(video) for video in videos[:30]],
                "errors": errors}

    async def _dashboard_video_details(self, token: str) -> dict:
        video = self._dashboard_videos[token]
        detail = await self.registry.get(video.site).get_video(video.url)
        if not detail.qualities:
            raise ValueError("No downloadable quality was found for this video.")
        self._dashboard_videos[token] = detail
        return {"type": "qualities", "token": token, "title": detail.title, "site": detail.site,
                "qualities": [{"index": i, "label": q.label, "size": q.file_size}
                              for i, q in enumerate(detail.qualities[:8])]}

    async def _announce_dashboard_url(self, url: str) -> None:
        self._dashboard_current_url = url
        if url == self._dashboard_last_url:
            return
        chat_value = os.getenv("DASHBOARD_ANNOUNCE_CHAT_ID", "").strip()
        preferred_chat = int(chat_value) if chat_value.lstrip("-").isdigit() else None
        candidates = []
        if preferred_chat is not None:
            candidates.append(preferred_chat)
        candidates.extend(self._owner_ids_ordered)
        # Preserve order while avoiding duplicate attempts.
        candidates = list(dict.fromkeys(candidates))
        if not candidates:
            raise RuntimeError(
                "No dashboard recipient configured. Set DASHBOARD_ANNOUNCE_CHAT_ID "
                "or add your Telegram user ID to OWNER_IDS."
            )
        last_error = None
        for chat_id in candidates:
            for attempt in range(1, 4):
                try:
                    await self.app.send_message(
                        chat_id=chat_id,
                        text=f"🌐 **MISSAV DASHBOARD READY**\n\n{url}\n\nKeep this private link secure.",
                        disable_web_page_preview=True,
                    )
                    self._dashboard_url_announced = True
                    self._dashboard_last_url = url
                    log.info("Public dashboard URL announced to Telegram chat %s", chat_id)
                    return
                except Exception as exc:
                    last_error = exc
                    log.exception(
                        "Dashboard URL delivery attempt %s/3 failed for chat %s",
                        attempt, chat_id,
                    )
                    if attempt < 3:
                        await asyncio.sleep(attempt * 2)
        raise RuntimeError(
            f"Public dashboard URL was generated, but Telegram delivery failed for {len(candidates)} configured recipient(s). "
            "Make sure the recipient has opened the bot and pressed /start."
) from last_error

    def _install_telegram_notification_guard(self) -> None:
        """Serialize all bot-generated text sends/edits and enforce a global cooldown."""
        for method_name in ("send_message", "send_photo", "edit_message_text", "edit_message_caption"):
            original = getattr(self.app, method_name)

            async def guarded(*args, _original=original, _name=method_name, **kwargs):
                async with self._telegram_notification_lock:
                    now = time.monotonic()
                    if now < self._telegram_notification_blocked_until:
                        log.debug("Skipping Telegram %s during global notification cooldown", _name)
                        return None
                    delay = max(4.0, float(os.getenv("TELEGRAM_NOTIFICATION_DELAY", "4")))
                    elapsed = now - self._telegram_notification_last
                    if elapsed < delay:
                        await asyncio.sleep(delay - elapsed)
                    if time.monotonic() < self._telegram_notification_blocked_until:
                        return None
                    try:
                        result = await _original(*args, **kwargs)
                    except Exception as exc:
                        if type(exc).__name__ == "FloodWait":
                            self._record_telegram_flood_wait(exc, action=_name)
                            return None
                        raise
                    self._telegram_notification_last = time.monotonic()
                    return result

            setattr(self.app, method_name, guarded)

    async def _send_video_with_bot_client(self, **kwargs):
        """Upload through the already-authorized bot client.

        Reusing the running client avoids importing a fresh bot authorization
        for every video, which can trigger Telegram auth.ImportBotAuthorization
        FloodWaits after repeated uploads.
        """
        async with self._telegram_upload_lock:
            if not self.app.is_connected:
                raise RuntimeError("Telegram bot client is not connected; refusing to create a new authorization.")
            return await self.app.send_video(**kwargs)

    def _consume_model_task_result(self, task: asyncio.Task) -> None:
        """Retrieve background-task exceptions so they never become orphaned."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error(
                "Random-model background task ended unexpectedly",
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    def _allowed(self, user_id: int) -> bool:
        return not self.owner_ids or user_id in self.owner_ids

    def _record_telegram_flood_wait(self, exc: Exception, *, action: str) -> None:
        wait_seconds = (
            getattr(exc, "value", None)
            or getattr(exc, "x", None)
            or getattr(exc, "seconds", None)
        )
        if wait_seconds is None:
            return
        wait_seconds = max(1.0, float(wait_seconds))
        self._telegram_notification_blocked_until = max(
            self._telegram_notification_blocked_until,
            time.monotonic() + wait_seconds,
        )
        log.warning(
            "Telegram %s suppressed; notification cooldown activated for %.1fs. Queue transfers continue.",
            action,
            wait_seconds,
        )

    def _queue_dashboard_markup(self):
        return InlineKeyboardMarkup([[
            InlineKeyboardButton("🔄 Refresh", callback_data="queue_dashboard_refresh")
        ]])

    async def _ensure_queue_dashboard(self, chat_id: int | str):
        # Queue status is now exposed through the web dashboard.
        return None

    def _render_queue_dashboard(self, state: dict, counts: dict | None = None) -> str:
        counts = counts or {}
        queued = counts.get("queued", "—")
        running = counts.get("running", "—")
        return (
            "📊 **MISSAV · QUEUE CENTER**\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ Successful uploads: **{state['completed']}**\n"
            f"❌ Failed jobs: **{state['failed']}**\n"
            f"⏳ Waiting: **{queued}** · Active: **{running}**\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "📥 **DOWNLOADING**\n"
            f"{state['download'][:900]}\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "📤 **UPLOADING**\n"
            f"{state['upload'][:900]}"
        )

    async def _update_queue_dashboard(
        self, chat_id: int | str, *, download: str | None = None,
        upload: str | None = None, force: bool = False,
    ) -> None:
        # Compatibility hook: no automatic Telegram queue notifications.
        return

    async def _queue_dashboard_loop(self) -> None:
        return

    async def _send_telegram_status_message(self, *, chat_id: int | str, text: str):
        """Automatic scanner notices are available on the web dashboard instead."""
        return

    async def _edit_telegram_status(self, message, text: str, **kwargs):
        """Edit a status message through the shared Telegram guard."""
        if message is None:
            return None
        return await message.edit_text(text, **kwargs)

    def _load_user_settings(self) -> dict[str, dict[str, str]]:
        try:
            data = json.loads(self._settings_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                settings: dict[str, dict[str, str]] = {}
                global_settings = data.get("__global__", {})
                if isinstance(global_settings, dict):
                    allowed_global = {"upload_chat_id", "upload_destination", "filenext_chat_id", "filenext_api_key", "progress_notifications"}
                    saved_global = {
                        key: str(global_settings.get(key) or "")
                        for key in allowed_global if key in global_settings
                    }
                    if saved_global:
                        settings["__global__"] = saved_global
                for user_id, value in data.items():
                    if user_id != "__global__" and isinstance(value, dict):
                        search_site = value.get("search_site", "both")
                        if search_site in {"both", "neporn", "1porn"}:
                            settings[str(user_id)] = {"search_site": search_site}
                return settings
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _save_settings(self) -> None:
        temporary = self._settings_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._user_settings, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(self._settings_path)
        try:
            self._settings_path.chmod(0o600)
        except OSError:
            pass

    def _default_search_site(self, user_id: int) -> str:
        return self._user_settings.get(str(user_id), {}).get("search_site", "both")

    def _set_default_search_site(self, user_id: int, site: str) -> None:
        if site not in {"both", "neporn", "1porn"}:
            raise ValueError("Unsupported search site")
        self._user_settings[str(user_id)] = {"search_site": site}
        self._save_settings()

    def _load_global_delivery_settings(self) -> None:
        saved = self._user_settings.get("__global__", {})
        self.progress_notifications = saved.get("progress_notifications", "1") != "0"
        if "upload_chat_id" in saved:
            telegram = saved.get("upload_chat_id", "")
            self.upload_chat_id = int(telegram) if telegram and str(telegram).lstrip("-").isdigit() else telegram or None
        if "filenext_chat_id" in saved:
            filenext = saved.get("filenext_chat_id", "")
            self.filenext_chat_id = int(filenext) if filenext and str(filenext).lstrip("-").isdigit() else filenext or None
        # A bot-saved key overrides the environment key; clearing it restores env fallback.
        saved_key = saved.get("filenext_api_key", "").strip()
        self.filenext_uploader.api_key = saved_key or os.getenv("FILENEXT_API_KEY", "").strip()
        destination = saved.get("upload_destination") or os.getenv("DEFAULT_UPLOAD_DESTINATION", "telegram")
        self.upload_destination = destination if destination in {"telegram", "filenext", "both"} else "telegram"

    def _save_global_delivery_settings(self) -> None:
        saved = self._user_settings.get("__global__", {})
        saved.update({
            "upload_chat_id": str(self.upload_chat_id) if self.upload_chat_id is not None else "",
            "upload_destination": self.upload_destination,
            "filenext_chat_id": str(self.filenext_chat_id) if self.filenext_chat_id is not None else "",
            "progress_notifications": "1" if self.progress_notifications else "0",
        })
        self._user_settings["__global__"] = saved
        self._save_settings()

    def _set_upload_chat_id(self, chat_id: int | str | None) -> None:
        self.upload_chat_id = chat_id
        self._save_global_delivery_settings()

    def _set_filenext_chat_id(self, chat_id: int | str | None) -> None:
        self.filenext_chat_id = chat_id
        self._save_global_delivery_settings()

    def _set_filenext_api_key(self, api_key: str | None) -> None:
        saved = self._user_settings.get("__global__", {})
        saved["filenext_api_key"] = (api_key or "").strip()
        self._user_settings["__global__"] = saved
        self.filenext_uploader.api_key = saved["filenext_api_key"] or os.getenv("FILENEXT_API_KEY", "").strip()
        self._save_settings()

    def _set_upload_destination(self, destination: str) -> None:
        if destination not in {"telegram", "filenext", "both"}:
            raise ValueError("Unsupported destination")
        if destination in {"filenext", "both"} and not self.filenext_uploader.configured():
            raise ValueError("Set FILENEXT_API_KEY before enabling FileNext.")
        self.upload_destination = destination
        self._save_global_delivery_settings()

    def _set_progress_notifications(self, enabled: bool) -> None:
        self.progress_notifications = bool(enabled)
        self._save_global_delivery_settings()

    def _has_delivery_destination(self) -> bool:
        return not (
            (self.upload_destination in {"telegram", "both"} and self.upload_chat_id is None)
            or (self.upload_destination in {"filenext", "both"} and not self.filenext_uploader.configured())
        )

    @staticmethod
    def _site_label(site: str) -> str:
        return {"both": "All sites", "neporn": "Neporn", "1porn": "1PORN"}[site]

    async def _show_command_catalog(self, message, *, edit: bool = False) -> None:
        owner = message.from_user.id in self.owner_ids
        lines = [
            "📚 **BOT COMMANDS**",
            "━━━━━━━━━━━━━━━━━━",
            "**🔎 Search & settings**",
            "/start — Open the main menu",
            "/help — Show help",
            "/commands — Show every command",
            "/sites — List available websites",
            "/site — Choose the default search site",
            "/upload — Configure delivery, FileNext API key and channels",
            "",
            "**📥 Downloads**",
            "Send a search phrase or supported page/video URL to start a download.",
            "/queue — View download queue and job statuses",
            "/dl1p — Randomly process 1PORN model pages",
            "/dlne — Randomly process Neporn model pages",
            "/dlstop — Stop the model run after its current model",
            "",
            "**🤖 Automation**",
            "/watch URL — Save a listing/page for monitoring",
            "/watches — List your saved pages",
            "/unwatch ID — Remove a saved page",
            "/auto status — Check automatic scanning",
            "/auto on — Enable automatic scanning",
            "/auto off — Pause automatic scanning",
        ]
        if owner:
            lines.extend(["", "**🛑 Owner controls**", "/cancel — Cancel active and queued jobs, stop model runs, pause scanning", "/dashboard — Get the current private dashboard URL"])
        lines.extend(["", "**Quick use**", "• Search: send a title or keyword.", "• Single download: send a video URL.", "• Batch download: send a people, collection, category or listing URL.", "• Upload destination: configure it with /upload."])
        text = "\n".join(lines)
        if edit:
            await message.edit_text(text, disable_web_page_preview=True)
        else:
            await message.reply_text(text, disable_web_page_preview=True)
    def _register_handlers(self) -> None:
        log.info("Registering Telegram message handlers.")
        @self.app.on_message(filters.private & filters.command(["start", "help"]))
        async def start_handler(_client, message):
            user_id = message.from_user.id if message.from_user else None
            command = (message.text or "").split(maxsplit=1)[0].split("@")[0].lstrip("/")
            log.info(
                "Incoming private /%s update: user_id=%s chat_id=%s message_id=%s",
                command or "unknown",
                user_id,
                message.chat.id if message.chat else None,
                message.id,
            )
            if user_id is None:
                log.warning("Ignoring /start or /help update without from_user.")
                return
            if not self._allowed(user_id):
                log.warning("Private /%s denied by OWNER_IDS: user_id=%s", command, user_id)
                try:
                    await message.reply_text("⛔ Access denied.")
                    log.info("Access-denied reply sent: user_id=%s", user_id)
                except Exception:
                    log.exception("Failed to send access-denied reply: user_id=%s", user_id)
                return
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("📚 All commands", callback_data="commands")],
                [InlineKeyboardButton("🔎 Search all sites", callback_data="search:all"),
                 InlineKeyboardButton("🌐 Sites", callback_data="sites")],
                [InlineKeyboardButton("⚙️ Search site settings", callback_data="site_settings")],
                [InlineKeyboardButton("📤 Upload channel", callback_data="upload_settings")],
                [InlineKeyboardButton("📋 Download queue", callback_data="queue")],
                [InlineKeyboardButton("👁 Saved pages", callback_data="watches"),
                 InlineKeyboardButton("🤖 Auto scan", callback_data="auto")],
                [InlineKeyboardButton("📥 Downloads help", callback_data="help:downloads")],
            ])
            log.info("Sending /start menu reply: user_id=%s", user_id)
            try:
                await message.reply_text(
                    "🎬 **MEDIA BOT**\n\nSearch Neporn and 1PORN, or send a supported "
                    "media, people, collection, category or listing URL to start downloading.",
                    reply_markup=keyboard,
                )
                log.info("Private /start menu reply sent: user_id=%s message_id=%s", user_id, message.id)
            except Exception:
                log.exception("Failed to send private /start menu reply: user_id=%s", user_id)

        log.info("Telegram /start and /help handlers registered.")
        @self.app.on_message(filters.private & filters.command("commands"))
        async def commands_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            await self._show_command_catalog(message)

        @self.app.on_message(filters.private & filters.command("pause"))
        async def pause_queue_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            self._dashboard_paused = True
            self._dashboard_activity = "Download queue paused from Telegram."
            await message.reply_text(
                "⏸ **Download queue paused.**\n"
                "The current transfer may finish, but no new queued job will start.\n"
                "Use /resume when you are ready."
            )

        @self.app.on_message(filters.private & filters.command("resume"))
        async def resume_queue_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            self._dashboard_paused = False
            self._queue_wakeup.set()
            self._dashboard_activity = "Downloads resumed from Telegram."
            await message.reply_text("▶️ **Download queue resumed.** Pending jobs can now start.")

        @self.app.on_message(filters.private & filters.command("dashboard"))
        async def dashboard_url_handler(_client, message):
            if message.from_user.id not in self.owner_ids:
                return await message.reply_text("⛔ This command is available to configured bot owners only.")
            url = self._dashboard_current_url
            if not url:
                return await message.reply_text(
                    "⏳ The dashboard tunnel is not ready yet. Try /dashboard again in a few seconds."
                )
            await message.reply_text(
                f"🌐 **CURRENT MISSAV DASHBOARD**\n\n{url}\n\nKeep this private link secure.",
                disable_web_page_preview=True,
            )

        @self.app.on_callback_query(filters.regex(r"^commands$"))
        async def commands_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer()
            await self._show_command_catalog(query.message, edit=True)

        @self.app.on_message(filters.private & filters.command(["dl1p", "dlne"]))
        async def random_model_command(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            if not self._has_delivery_destination():
                return await message.reply_text("⚙️ Configure the selected upload destination in /upload first.")
            if self._model_run_task and not self._model_run_task.done():
                return await message.reply_text("⚠️ A random-model run is already active. Use /dlstop to stop after the current model.")
            command = (message.text or "").split()[0].split("@", 1)[0].lower()
            site = {"/dl1p": "1porn", "/dlne": "neporn"}[command]
            self._model_run_stop.clear()
            self._model_run_task = asyncio.create_task(
                self._run_random_models(message, site),
                name=f"missav-random-models-{site}",
            )
            self._model_run_task.add_done_callback(self._consume_model_task_result)
            await message.reply_text(
                f"🎲 **{site.upper()} random-model run started**\n"
                "I’ll randomize the discovered model list, queue every video from one model, "
                "wait for that model’s queued uploads to finish, then move to the next model.\n"
                "Use /dlstop to stop after the current model."
            )

        @self.app.on_message(filters.private & filters.command("dlstop"))
        async def random_model_stop_command(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            if not self._model_run_task or self._model_run_task.done():
                return await message.reply_text("No random-model run is active.")
            self._model_run_stop.set()
            await message.reply_text("🛑 Stop requested. The current model will finish its queued videos; no next model will be started.")

        @self.app.on_message(filters.private & filters.command(["cancel", "cancelall"]))
        async def cancel_all_handler(_client, message):
            if not self.owner_ids or message.from_user.id not in self.owner_ids:
                return await message.reply_text("⛔ /cancel is restricted to configured bot owners. Set OWNER_IDS first.")
            self._pending_filenext_key.discard(message.from_user.id)
            self._pending_filenext_channel.discard(message.from_user.id)
            self._pending_upload_channel.discard(message.from_user.id)

            # Stop producers first so they cannot enqueue more jobs during cancellation.
            await asyncio.to_thread(self.job_store.set_automation_enabled, False)
            if self._model_run_task and not self._model_run_task.done():
                self._model_run_task.cancel()
                try:
                    await self._model_run_task
                except asyncio.CancelledError:
                    pass
            if self._scanner_task and not self._scanner_task.done():
                self._scanner_task.cancel()
                try:
                    await self._scanner_task
                except asyncio.CancelledError:
                    pass
                self._scanner_task = asyncio.create_task(
                    self._auto_scanner_loop(),
                    name="missav-auto-scanner",
                )

            cancelled = await asyncio.to_thread(self.job_store.cancel_active_jobs)
            active_id = self._active_job_id
            if active_id is not None and self._queue_worker_task and not self._queue_worker_task.done():
                self._cancel_current_job = True
                self._queue_worker_task.cancel()
                # Let the queue worker handle cancellation, clean temporary files,
                # and continue waiting for new jobs rather than killing the worker.
                await asyncio.sleep(0)

            self._queue_wakeup.set()
            await message.reply_text(
                "🛑 **GLOBAL DOWNLOAD CANCELLATION**\n"
                f"🚫 Queue jobs cancelled: {cancelled}\n"
                f"⚙️ Active transfer: {'interrupted' if active_id is not None else 'none'}\n"
                "🤖 Random-model run stopped.\n"
                "⏸ Automatic scanning paused.\n\n"
                "Completed uploads and history were kept. Use /auto on to resume automatic scanning."
            )

        @self.app.on_message(filters.private & filters.command("upload"))
        async def upload_settings_command(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            await self._show_upload_settings(message)

        @self.app.on_callback_query(filters.regex(r"^upload_settings$"))
        async def upload_settings_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer()
            await self._show_upload_settings(query.message, edit=True)

        @self.app.on_callback_query(filters.regex(r"^upload_set$"))
        async def upload_set_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            self._pending_upload_channel.add(query.from_user.id)
            await query.answer()
            await query.message.edit_text(
                "📤 **Set upload channel**\n\nSend the channel ID (for example -1001234567890) "
                "or public username (@channelname). You can also forward a text post from a private channel.\n\n"
                "The bot must be an administrator with post permission.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✖️ Cancel setup", callback_data="upload_setup_cancel")
                ]]),
            )

        @self.app.on_callback_query(filters.regex(r"^upload_setup_cancel$"))
        async def upload_setup_cancel_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            self._pending_upload_channel.discard(query.from_user.id)
            self._pending_filenext_channel.discard(query.from_user.id)
            self._pending_filenext_key.discard(query.from_user.id)
            await query.answer("Setup cancelled.")
            await self._show_upload_settings(query.message, edit=True)

        @self.app.on_callback_query(filters.regex(r"^upload_clear$"))
        async def upload_clear_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            self._set_upload_chat_id(None)
            await query.answer("Upload channel cleared.")
            await self._show_upload_settings(query.message, edit=True)

        @self.app.on_callback_query(filters.regex(r"^destination:(telegram|filenext|both)$"))
        async def destination_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            destination = query.data.split(":", 1)[1]
            try:
                self._set_upload_destination(destination)
            except ValueError as exc:
                return await query.answer(str(exc), show_alert=True)
            await query.answer(f"Destination set to {destination.upper()}.")
            await self._show_upload_settings(query.message, edit=True)

        @self.app.on_callback_query(filters.regex(r"^filenext_key_set$"))
        async def filenext_key_set_callback(_client, query):
            if not self.owner_ids or query.from_user.id not in self.owner_ids:
                return await query.answer("Configure OWNER_IDS; only configured owners can manage API keys.", show_alert=True)
            self._pending_filenext_key.add(query.from_user.id)
            await query.answer()
            await query.message.edit_text(
                "🔑 **Set FileNext API key**\n\n"
                "Send your API key in your next private message. The bot will save it in its "
                "private settings backup, hide it from status messages, and attempt to delete "
                "the message containing the key. Tap Cancel setup to abort.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✖️ Cancel setup", callback_data="upload_setup_cancel")
                ]]),
            )

        @self.app.on_callback_query(filters.regex(r"^filenext_key_clear$"))
        async def filenext_key_clear_callback(_client, query):
            if not self.owner_ids or query.from_user.id not in self.owner_ids:
                return await query.answer("Configure OWNER_IDS; only configured owners can manage API keys.", show_alert=True)
            self._set_filenext_api_key(None)
            await query.answer("Bot-saved key removed; environment key remains active if configured.")
            await self._show_upload_settings(query.message, edit=True)

        @self.app.on_callback_query(filters.regex(r"^filenext_set$"))
        async def filenext_set_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            if not self.filenext_uploader.configured():
                return await query.answer("Set FILENEXT_API_KEY in Colab credentials first.", show_alert=True)
            self._pending_filenext_channel.add(query.from_user.id)
            await query.answer()
            await query.message.edit_text(
                "☁️ **Set FileNext link channel**\n\nSend the channel ID (-100...) or @username. "
                "You can also forward a post from a private channel. The bot must be an administrator "
                "with permission to post.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✖️ Cancel setup", callback_data="upload_setup_cancel")
                ]]),
            )

        @self.app.on_callback_query(filters.regex(r"^filenext_clear$"))
        async def filenext_clear_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            self._set_filenext_chat_id(None)
            await query.answer("FileNext link channel cleared.")
            await self._show_upload_settings(query.message, edit=True)

        @self.app.on_message(filters.private & filters.command("queue"))
        async def queue_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            counts = await asyncio.to_thread(self.job_store.counts)
            jobs = await asyncio.to_thread(self.job_store.list_jobs, limit=12)
            lines = [
                "📋 **DOWNLOAD QUEUE**",
                f"⏳ Queued: {counts['queued']} · ⚙️ Running: {counts['running']}",
                f"✅ Completed: {counts['completed']} · ❌ Failed: {counts['failed']}",
                f"🚫 Cancelled: {counts['cancelled']}",
                "",
            ]
            for job in jobs:
                lines.append(
                    f"#{job.id} · {job.status.upper()} · {job.source[:65]}"
                )
                if job.last_error and job.status == "failed":
                    lines.append(f"   Error: {job.last_error[:120]}")
            await message.reply_text("\n".join(lines))

        @self.app.on_callback_query(filters.regex(r"^queue$"))
        async def queue_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer("Refreshing queue…")
            counts = await asyncio.to_thread(self.job_store.counts)
            jobs = await asyncio.to_thread(self.job_store.list_jobs, limit=12)
            lines = [
                "📋 **DOWNLOAD QUEUE**",
                f"⏳ Queued: {counts['queued']} · ⚙️ Running: {counts['running']}",
                f"✅ Completed: {counts['completed']} · ❌ Failed: {counts['failed']}",
                f"🚫 Cancelled: {counts['cancelled']}",
                "",
            ]
            for job in jobs:
                lines.append(f"#{job.id} · {job.status.upper()} · {job.source[:65]}")
            lines.append("\nUse /queue to refresh this view.")
            await query.message.edit_text("\n".join(lines))

        @self.app.on_callback_query(filters.regex(r"^queue_dashboard_refresh$"))
        async def queue_dashboard_refresh_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer("Queue refreshed.")
            await self._update_queue_dashboard(query.message.chat.id, force=True)

        @self.app.on_message(filters.private & filters.command("watch"))
        async def watch_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            parts = (message.text or "").split(maxsplit=1)
            if len(parts) != 2:
                return await message.reply_text(
                    "Usage: /watch followed by a supported source listing URL"
                )
            url = parts[1].strip()
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            site = (
                "neporn" if host == "neporn.com"
                else "1porn" if host in {"1porn.tv", "www.1porn.tv"}
                else None
            )
            if not site or parsed.scheme != "https":
                return await message.reply_text("Only HTTPS Neporn and 1PORN listing URLs can be watched.")
            try:
                page = await self.registry.get(site).list_page(url)
                if not page.items:
                    return await message.reply_text("No videos found. Check the page URL before saving it.")
                watch, created = await asyncio.to_thread(
                    self.job_store.add_watch,
                    site=site,
                    url=url,
                    owner_id=message.from_user.id,
                )
                self._scanner_wakeup.set()
                await message.reply_text(
                    f"{'✅ Saved' if created else '♻️ Already watching'} page #{watch.id}.\n"
                    f"🌐 {site.upper()} · {len(page.items)} videos currently visible.\n"
                    "Use /auto on to enable scheduled scanning, and /watches to manage saved pages."
                )
            except Exception as exc:
                log.exception("Watch page validation failed")
                await message.reply_text(f"Could not validate this page: {type(exc).__name__}: {exc}")

        @self.app.on_message(filters.private & filters.command("watches"))
        async def watches_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            watches = await asyncio.to_thread(
                self.job_store.list_watches, owner_id=message.from_user.id
            )
            if not watches:
                return await message.reply_text("No saved pages. Add one with /watch URL.")
            lines = ["👁 **SAVED PAGES**"]
            for watch in watches:
                lines.append(
                    f"#{watch.id} · {watch.site.upper()} · "
                    f"{'scanned' if watch.last_scanned_at else 'waiting for first scan'}\n"
                    f"{watch.url}"
                )
            lines.append("\nRemove a page with /unwatch ID.")
            await message.reply_text("\n".join(lines), disable_web_page_preview=True)

        @self.app.on_message(filters.private & filters.command("unwatch"))
        async def unwatch_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            parts = (message.text or "").split(maxsplit=1)
            if len(parts) != 2 or not parts[1].isdigit():
                return await message.reply_text("Usage: /unwatch ID")
            removed = await asyncio.to_thread(
                self.job_store.remove_watch,
                int(parts[1]),
                owner_id=message.from_user.id,
            )
            await message.reply_text("🗑 Saved page removed." if removed else "Page ID not found in your watchlist.")

        @self.app.on_message(filters.private & filters.command("auto"))
        async def auto_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            parts = (message.text or "").split(maxsplit=1)
            action = parts[1].strip().lower() if len(parts) == 2 else "status"
            if action not in {"on", "off", "status"}:
                return await message.reply_text("Usage: /auto on, /auto off, or /auto status")
            if action in {"on", "off"}:
                enabled = action == "on"
                await asyncio.to_thread(self.job_store.set_automation_enabled, enabled)
                if enabled:
                    self._scanner_wakeup.set()
            else:
                enabled = await asyncio.to_thread(self.job_store.automation_enabled)
            watches = await asyncio.to_thread(self.job_store.list_watches)
            await message.reply_text(
                f"🤖 **Automatic scanning: {'ON' if enabled else 'OFF'}**\n"
                f"👁 Saved pages: {len(watches)}\n"
                "Scan interval: 15 minutes · Maximum 2 pages per saved source per cycle."
            )

        @self.app.on_callback_query(filters.regex(r"^watches$"))
        async def watches_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            watches = await asyncio.to_thread(
                self.job_store.list_watches, owner_id=query.from_user.id
            )
            await query.answer()
            if not watches:
                return await query.message.edit_text("No saved pages yet. Send /watch URL to add one.")
            lines = ["👁 **SAVED PAGES**"]
            for watch in watches:
                lines.append(f"#{watch.id} · {watch.site.upper()} · {watch.url}")
            lines.append("\nUse /unwatch ID to remove a page.")
            await query.message.edit_text("\n".join(lines), disable_web_page_preview=True)

        @self.app.on_callback_query(filters.regex(r"^auto$"))
        async def auto_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            enabled = await asyncio.to_thread(self.job_store.automation_enabled)
            await query.answer()
            await query.message.edit_text(
                f"🤖 **Automatic scanning: {'ON' if enabled else 'OFF'}**\n"
                "Scan interval: 15 minutes · Up to 2 pages per saved source per cycle.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("▶️ Enable", callback_data="autoset:on"),
                     InlineKeyboardButton("⏸ Disable", callback_data="autoset:off")],
                    [InlineKeyboardButton("👁 Saved pages", callback_data="watches")],
                ]),
            )

        @self.app.on_callback_query(filters.regex(r"^autoset:"))
        async def auto_set_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            enabled = query.data.endswith(":on")
            await asyncio.to_thread(self.job_store.set_automation_enabled, enabled)
            if enabled:
                self._scanner_wakeup.set()
            await query.answer("Automatic scanning enabled." if enabled else "Automatic scanning disabled.")
            await query.message.edit_text(
                f"🤖 **Automatic scanning: {'ON' if enabled else 'OFF'}**\n"
                "Use /watch URL to save pages and /watches to manage them."
            )

        @self.app.on_message(filters.private & filters.command("sites"))
        async def sites_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            await message.reply_text(
                "🌐 **Enabled websites**\n\n• Neporn\n• 1PORN\n\n"
                "Use the ⚙️ Search site settings button to choose your default."
            )

        @self.app.on_message(filters.private & filters.command("site"))
        async def site_settings_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            current = self._default_search_site(message.from_user.id)
            buttons = [
                [InlineKeyboardButton(
                    ("✓ " if site == current else "") + self._site_label(site),
                    callback_data=f"sitepref:{site}",
                )]
                for site in ("both", "neporn", "1porn")
            ]
            await message.reply_text(
                f"⚙️ **Default search site**\nCurrent: **{self._site_label(current)}**\n\n"
                "Choose which website(s) plain-text searches should use by default:",
                reply_markup=InlineKeyboardMarkup(buttons),
            )

        @self.app.on_callback_query(filters.regex(r"^site_settings$"))
        async def site_settings_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            current = self._default_search_site(query.from_user.id)
            buttons = [
                [InlineKeyboardButton(
                    ("✓ " if site == current else "") + self._site_label(site),
                    callback_data=f"sitepref:{site}",
                )]
                for site in ("both", "neporn", "1porn")
            ]
            await query.answer()
            await query.message.edit_text(
                f"⚙️ **Default search site**\nCurrent: **{self._site_label(current)}**\n\n"
                "Choose which website(s) plain-text searches should use by default:",
                reply_markup=InlineKeyboardMarkup(buttons),
            )

        @self.app.on_callback_query(filters.regex(r"^sitepref:"))
        async def site_preference_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            site = query.data.split(":", 1)[1]
            if site not in {"both", "neporn", "1porn"}:
                return await query.answer("Invalid site.", show_alert=True)
            self._set_default_search_site(query.from_user.id, site)
            await query.answer("Default saved.")
            await query.message.edit_text(
                f"✅ **Default search site updated**\n"
                f"New default: **{self._site_label(site)}**\n"
                "You can still choose a different site for an individual search."
            )

        @self.app.on_callback_query(filters.regex(r"^sites$"))
        async def sites_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer()
            await query.message.edit_text("🌐 **Enabled websites**\n\n• Neporn\n• 1PORN\n")

        @self.app.on_callback_query(filters.regex(r"^help:downloads$"))
        async def help_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer()
            await query.message.edit_text(
                "📥 **How to download**\n\n"
                "• Send a search phrase, then choose Neporn, 1PORN, Both, or your saved default.\n"
                "• Use /site to set your personal default search site.\n"
                "• Send a video URL for one video.\n"
                "• Send a people/collection/category/listing URL for a batch.\n"
                "• Choose a result, then choose its quality.\n"
                "• Use /queue to monitor queued, active, completed and failed jobs.\n"
                "• Use /dl1p or /dlne to process all discovered models in random order, one model at a time.\n"
                "• Use /dlstop to stop after the current model finishes."
            )

        @self.app.on_message(filters.private & filters.text & ~filters.command(["start", "help", "commands", "sites", "site", "upload", "cancel", "queue", "watch", "watches", "unwatch", "auto", "dl1p", "dlne", "dlstop", "cancelall"]))
        async def text_handler(_client, message):
            if not self._allowed(message.from_user.id):
                return await message.reply_text("⛔ Access denied.")
            text = (message.text or "").strip()
            if message.from_user.id in self._pending_upload_channel:
                return await self._handle_upload_channel_input(message, text)
            if message.from_user.id in self._pending_filenext_channel:
                return await self._handle_filenext_channel_input(message, text)
            if message.from_user.id in self._pending_filenext_key:
                return await self._handle_filenext_key_input(message, text)
            pending_token = self._pending_batch_counts.get(message.from_user.id)
            if pending_token:
                pending_page = self._pages.get(pending_token)
                if not pending_page:
                    self._pending_batch_counts.pop(message.from_user.id, None)
                    return await message.reply_text("That batch expired. Send the source page URL again.")
                maximum = len(pending_page.items)
                if not text.isdigit() or not 1 <= int(text) <= maximum:
                    return await message.reply_text(f"Send a number from 1 to {maximum}.")
                self._pending_batch_counts.pop(message.from_user.id, None)
                self._batch_limits[pending_token] = int(text)
                return await message.reply_text(
                    f"✅ Custom batch size set to {text} videos.",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            f"⬇️ Continue with {text} videos",
                            callback_data=f"batch:{pending_token}",
                        )
                    ]]),
                )
            match = URL_RE.search(text)
            if match:
                await self._handle_url(message, match.group(0).rstrip(").,]"))
            else:
                await self._handle_search(message, text)

        @self.app.on_callback_query(filters.regex(r"^searchsite:"))
        async def search_site_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            _, token, selected = query.data.split(":")
            pending = self._pending_searches.get(token)
            if not pending or pending[0] != query.from_user.id:
                return await query.answer("This search selection expired. Send the search again.", show_alert=True)
            if selected == "default":
                selected = self._default_search_site(query.from_user.id)
            if selected not in {"both", "neporn", "1porn"}:
                return await query.answer("Invalid site.", show_alert=True)
            self._pending_searches.pop(token, None)
            await query.answer(f"Searching {self._site_label(selected)}…")
            await self._execute_search(query.message, pending[1], selected)

        @self.app.on_callback_query(filters.regex(r"^video:"))
        async def video_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer("Loading video details…")
            token = query.data.split(":", 1)[1]
            video = self._videos.get(token)
            if not video:
                return await query.message.reply_text("This selection expired. Send the link or search again.")
            try:
                adapter = self.registry.get(video.site)
                detail = await adapter.get_video(video.url)
                if not detail.qualities:
                    return await query.message.reply_text(
                        f"⚠️ No downloadable MP4 quality was found for **{detail.title}**."
                    )
                self._videos[token] = detail
                buttons = [
                    [InlineKeyboardButton(
                        f"⬇️ {quality.label}",
                        callback_data=f"quality:{token}:{index}",
                    )]
                    for index, quality in enumerate(detail.qualities[:8])
                ]
                await query.message.reply_text(
                    f"🎬 **{detail.title}**\n🌐 {detail.site}\n"
                    f"👥 {', '.join(detail.people) if detail.people else 'No people metadata'}\n"
                    "Choose quality:",
                    reply_markup=InlineKeyboardMarkup(buttons),
                )
            except Exception as exc:
                log.exception("Video detail failed")
                await query.message.reply_text(f"❌ Could not read video details: {exc}")

        @self.app.on_callback_query(filters.regex(r"^quality:"))
        async def quality_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer("Starting download…")
            _, token, raw_index = query.data.split(":")
            video = self._videos.get(token)
            if not video:
                return await query.message.reply_text("This selection expired. Please send the URL again.")
            try:
                index = int(raw_index)
                quality = video.qualities[index]
            except (ValueError, IndexError):
                return await query.message.reply_text("Invalid quality selection.")
            await self._enqueue_download(query.message, video, quality)

        @self.app.on_callback_query(filters.regex(r"^batchlimit:"))
        async def batch_limit_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            _, token, raw_limit = query.data.split(":")
            page = self._pages.get(token)
            if not page:
                return await query.answer("This batch expired.", show_alert=True)
            limit = min(int(raw_limit), len(page.items))
            self._batch_limits[token] = limit
            await query.answer(f"Selected first {limit} videos.")
            await query.message.reply_text(
                f"📦 Ready to process the first {limit} of {len(page.items)} videos.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        f"⬇️ Continue with {limit} videos",
                        callback_data=f"batch:{token}",
                    )
                ]]),
            )

        @self.app.on_callback_query(filters.regex(r"^batchcustom:"))
        async def batch_custom_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            token = query.data.split(":", 1)[1]
            if token not in self._pages:
                return await query.answer("This batch expired.", show_alert=True)
            self._pending_batch_counts[query.from_user.id] = token
            await query.answer()
            await query.message.reply_text(
                f"🔢 Send the number of videos to download (1–{len(self._pages[token].items)})."
            )

        @self.app.on_callback_query(filters.regex(r"^batch:"))
        async def batch_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer("Checking available qualities…")
            token = query.data.split(":", 1)[1]
            page = self._pages.get(token)
            if not page:
                return await query.message.reply_text("This batch expired. Send the page URL again.")
            try:
                first = await self.registry.get(page.items[0].site).get_video(page.items[0].url)
                labels = tuple(dict.fromkeys(q.label for q in first.qualities))
                self._batch_qualities[token] = labels
                buttons = [[InlineKeyboardButton(
                    "⭐ Best available for each video",
                    callback_data=f"batchrun:{token}:best",
                )]]
                for index, label in enumerate(labels[:6]):
                    buttons.append([InlineKeyboardButton(
                        f"⬇️ {label} (fallback if unavailable)",
                        callback_data=f"batchrun:{token}:{index}",
                    )])
                if not labels:
                    return await query.message.reply_text("No downloadable quality found on the first video.")
                await query.message.reply_text(
                    f"📦 **Batch quality**\n{len(page.items)} videos detected. "
                    "Choose a preferred quality; videos without it use their best available quality.",
                    reply_markup=InlineKeyboardMarkup(buttons),
                )
            except Exception as exc:
                log.exception("Batch quality discovery failed")
                await query.message.reply_text(f"Could not inspect batch qualities: {exc}")

        @self.app.on_callback_query(filters.regex(r"^batchrun:"))
        async def batch_run_callback(_client, query):
            if not self._allowed(query.from_user.id):
                return await query.answer("Access denied.", show_alert=True)
            await query.answer("Starting batch…")
            _, token, choice = query.data.split(":")
            page = self._pages.get(token)
            if not page:
                return await query.message.reply_text("This batch expired. Send the page URL again.")
            labels = self._batch_qualities.get(token, ())
            preferred = labels[int(choice)] if choice != "best" and choice.isdigit() and int(choice) < len(labels) else None
            await self._run_batch(query.message, page, preferred, self._batch_limits.get(token))

    async def _handle_search(self, message, query: str) -> None:
        if not query:
            return await message.reply_text("Send a search phrase or a supported site URL.")
        token = uuid.uuid4().hex[:10]
        self._pending_searches[token] = (message.from_user.id, query)
        default_site = self._default_search_site(message.from_user.id)
        buttons = [
            [InlineKeyboardButton(
                f"⭐ Use default · {self._site_label(default_site)}",
                callback_data=f"searchsite:{token}:default",
            )],
            [
                InlineKeyboardButton("Neporn", callback_data=f"searchsite:{token}:neporn"),
                InlineKeyboardButton("1PORN", callback_data=f"searchsite:{token}:1porn"),
            ],
            [InlineKeyboardButton("🔎 Both sites", callback_data=f"searchsite:{token}:both")],
        ]
        await message.reply_text(
            f"🔎 **Search:** {query}\nChoose where to search:",
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def _execute_search(self, status, query: str, selected_site: str) -> None:
        sites = tuple(self.registry.list_sites()) if selected_site == "both" else (selected_site,)
        await self._edit_telegram_status(status, 
            f"🔎 Searching **{self._site_label(selected_site)}**…"
        )

        async def one(site: str):
            try:
                return await self.registry.get(site).search(query)
            except Exception as exc:  # noqa: BLE001 - isolate failures per website
                log.warning("%s search failed: %s", site, exc)
                return None

        pages = await asyncio.gather(*(one(site) for site in sites))
        videos = [video for page in pages if page for video in page.items]
        if not videos:
            return await self._edit_telegram_status(status, 
                f"No results found on {self._site_label(selected_site)}, or the site is temporarily unavailable."
            )
        buttons = []
        for video in videos[:20]:
            token = uuid.uuid4().hex[:10]
            self._videos[token] = video
            buttons.append([InlineKeyboardButton(
                f"{video.site.upper()} · {video.title[:48]}",
                callback_data=f"video:{token}",
            )])
        await self._edit_telegram_status(status, 
            f"🔎 **Results for:** {query}\n"
            f"🌐 Searched: {self._site_label(selected_site)}\n"
            f"Found {len(videos)} result(s). Choose a video:",
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def _handle_url(self, message, url: str) -> None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        site = "neporn" if host == "neporn.com" else "1porn" if host in {"1porn.tv", "www.1porn.tv"} else None
        if not site:
            return await message.reply_text("❌ This website is not supported.")
        adapter = self.registry.get(site)
        path = parsed.path.lower()
        is_video = "/video/" in path if site == "neporn" else "/videos/" in path
        if is_video:
            token = uuid.uuid4().hex[:10]
            self._videos[token] = Video(site, url, "Loading…", url)
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("🎬 Load video & qualities", callback_data=f"video:{token}")
            ]])
            return await message.reply_text(f"Detected a {site} video URL.", reply_markup=keyboard)
        if not hasattr(adapter, "list_page"):
            return await message.reply_text("This page type is not supported by the site adapter yet.")
        path_parts = {part for part in path.split("/") if part}
        if path_parts & {"model", "models", "performer", "performers", "people"}:
            listing_type = "people"
        elif path_parts & {"channel", "channels", "studio", "studios", "site", "sites", "collection", "collections"}:
            listing_type = "collection"
        else:
            listing_type = "listing"
        status = await message.reply_text(
            f"🔍 Scanning {site} {listing_type} page · following pagination…"
        )
        try:
            collected = []
            seen_urls = set()
            seen_pages = set()
            next_url = url
            remaining_url = None
            page_number = 0
            max_pages = 30 if site == "1porn" else 10
            for page_number in range(1, max_pages + 1):
                if next_url in seen_pages:
                    remaining_url = None
                    break
                seen_pages.add(next_url)
                page = await adapter.list_page(next_url)
                for video in page.items:
                    if video.url not in seen_urls:
                        seen_urls.add(video.url)
                        collected.append(video)
                if not page.next_url:
                    remaining_url = None
                    break
                next_url = page.next_url
                remaining_url = next_url
                await self._edit_telegram_status(status, 
                    f"🔍 Scanning {site} {listing_type} · page {page_number}/{max_pages}\n"
                    f"Videos discovered: {len(collected)}"
                )
            if not collected:
                return await self._edit_telegram_status(status, 
                    "No video entries found. The page layout may need a site-specific parser."
                )
            page = SearchPage(
                site=site,
                query=url,
                items=tuple(collected),
                has_next=remaining_url is not None,
                next_url=remaining_url,
            )
            token = uuid.uuid4().hex[:10]
            self._pages[token] = page
            self._batch_limits[token] = None
            buttons = [
                [InlineKeyboardButton("⬇️ Download all videos", callback_data=f"batch:{token}")],
                [
                    InlineKeyboardButton("First 5", callback_data=f"batchlimit:{token}:5"),
                    InlineKeyboardButton("First 10", callback_data=f"batchlimit:{token}:10"),
                    InlineKeyboardButton("First 20", callback_data=f"batchlimit:{token}:20"),
                ],
                [
                    InlineKeyboardButton("First 50", callback_data=f"batchlimit:{token}:50"),
                    InlineKeyboardButton("Custom N", callback_data=f"batchcustom:{token}"),
                ],
            ]
            for video in page.items[:10]:
                video_token = uuid.uuid4().hex[:10]
                self._videos[video_token] = video
                buttons.append([InlineKeyboardButton(
                    f"{video.site.upper()} · {video.title[:42]}",
                    callback_data=f"video:{video_token}",
                )])
            suffix = "\nMore pages remain; send the next-page URL to continue." if page.has_next else ""
            await self._edit_telegram_status(status, 
                f"📚 **{listing_type.title()} scan complete**\nSite: {site}\n"
                f"Pages scanned: {page_number}\nVideos found: {len(page.items)}"
                f"{suffix}\nChoose how many videos to download, or open an individual video:",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
        except Exception as exc:
            log.exception("URL listing failed")
            await self._edit_telegram_status(status, f"❌ Could not scan this page: {exc}")

    async def _run_batch(
        self,
        message,
        page: SearchPage,
        preferred_quality: str | None = None,
        limit: int | None = None,
    ) -> None:
        if limit is not None:
            page = SearchPage(
                site=page.site,
                query=page.query,
                items=page.items[:limit],
                page=page.page,
                has_next=page.has_next,
                next_url=page.next_url,
            )
        if not self._has_delivery_destination():
            await message.reply_text("⚙️ Configure the selected upload destination in /upload before starting a batch.")
            return

        status = await self._ensure_queue_dashboard(message.chat.id)
        batch_id = uuid.uuid4().hex
        batch = {
            "status": status,
            "total": 0,
            "completed": 0,
            "failed": 0,
            "current": None,
            "duplicates": 0,
            "queue_errors": 0,
            "producer_done": False,
        }
        self._batch_runs[batch_id] = batch
        semaphore = asyncio.Semaphore(
            max(1, min(12, int(os.getenv("METADATA_RESOLVER_WORKERS", "4"))))
        )
        counter_lock = asyncio.Lock()

        async def resolve_one(video: Video) -> None:
            try:
                async with semaphore:
                    detail = await self.registry.get(video.site).get_video(video.url)
                    if not detail.qualities:
                        async with counter_lock:
                            batch["queue_errors"] += 1
                        return
                quality = next(
                    (
                        item for item in detail.qualities
                        if preferred_quality
                        and item.label.casefold() == preferred_quality.casefold()
                    ),
                    detail.qualities[0],
                )
                # Keep the claim lock only around the short enqueue + counter
                # update. The network metadata request above never blocks the
                # download worker.
                async with self._queue_claim_lock:
                    _job, created = await self._enqueue_job(
                        detail,
                        quality,
                        chat_id=message.chat.id,
                        batch_id=batch_id,
                    )
                    if created:
                        batch["total"] += 1
                    else:
                        batch["duplicates"] += 1
            except Exception:
                async with counter_lock:
                    batch["queue_errors"] += 1
                log.exception("Could not queue batch item: %s", video.url)

        await self._update_queue_dashboard(
            message.chat.id,
            download=f"Resolving {len(page.items)} video links; downloads start as each link is ready."
        )
        await asyncio.gather(*(resolve_one(video) for video in page.items))
        batch["producer_done"] = True
        await message.reply_text(
            "✅ Batch added to queue. Jobs: {} · Duplicates: {} · Skipped/errors: {}.\n"
            "Monitor download and upload activity on the web dashboard.".format(
                batch["total"], batch["duplicates"], batch["queue_errors"]
            )
        )
        await self._edit_batch_status(batch)
        self._queue_wakeup.set()

    @staticmethod
    def _video_payload(video: Video, quality: VideoQuality) -> dict:
        return {
            "video": {
                "site": video.site,
                "video_id": video.video_id,
                "title": video.title,
                "url": video.url,
                "thumbnail": video.thumbnail,
                "duration_seconds": video.duration_seconds,
                "people": list(video.people),
                "categories": list(video.categories),
                "metadata": video.metadata,
                "content_identity": video.content_identity,
            },
            "quality": {
                "label": quality.label,
                "url": quality.url,
                "file_size": quality.file_size,
                "filename": quality.filename,
                "headers": quality.headers,
            },
        }

    @staticmethod
    def _restore_job_media(payload: dict) -> tuple[Video, VideoQuality]:
        raw_video = payload["video"]
        raw_quality = payload["quality"]
        video = Video(
            site=raw_video["site"],
            video_id=raw_video["video_id"],
            title=raw_video["title"],
            url=raw_video["url"],
            thumbnail=raw_video.get("thumbnail"),
            duration_seconds=raw_video.get("duration_seconds"),
            people=tuple(raw_video.get("people") or raw_video.get("models") or ()),
            content_identity=raw_video.get("content_identity"),
            categories=tuple(raw_video.get("categories") or ()),
            # The adapter validates that the selected quality is a member of
            # video.qualities. Queue payloads store the selected quality separately,
            # so restore it onto the Video before passing both to the adapter.
            qualities=(),
            metadata=raw_video.get("metadata") or {},
        )
        quality = VideoQuality(
            label=raw_quality["label"],
            url=raw_quality["url"],
            file_size=raw_quality.get("file_size"),
            filename=raw_quality.get("filename"),
            headers=raw_quality.get("headers") or {},
        )
        video = Video(
            site=video.site,
            video_id=video.video_id,
            title=video.title,
            url=video.url,
            thumbnail=video.thumbnail,
            duration_seconds=video.duration_seconds,
            people=video.people,
            categories=video.categories,
            qualities=(quality,),
            metadata=video.metadata,
            content_identity=video.content_identity,
        )
        return video, quality

    async def _show_upload_settings(self, message, *, edit: bool = False) -> None:
        telegram_channel = str(self.upload_chat_id) if self.upload_chat_id is not None else "Not configured"
        filenext_channel = str(self.filenext_chat_id) if self.filenext_chat_id is not None else "Private chat fallback"
        rows = [
            [
                InlineKeyboardButton(("✓ " if self.upload_destination == "telegram" else "") + "📨 Telegram", callback_data="destination:telegram"),
                InlineKeyboardButton(("✓ " if self.upload_destination == "filenext" else "") + "☁️ FileNext", callback_data="destination:filenext"),
                InlineKeyboardButton(("✓ " if self.upload_destination == "both" else "") + "🔁 Both", callback_data="destination:both"),
            ],
            [InlineKeyboardButton("➕ Add / change Telegram channel", callback_data="upload_set")],
            [InlineKeyboardButton("🔑 Add / change FileNext API key", callback_data="filenext_key_set")],
            [InlineKeyboardButton("➕ Set FileNext link channel", callback_data="filenext_set")],
        ]
        if self.upload_chat_id is not None:
            rows.append([InlineKeyboardButton("🗑 Remove Telegram channel", callback_data="upload_clear")])
        if self.filenext_chat_id is not None:
            rows.append([InlineKeyboardButton("🗑 Remove FileNext link channel", callback_data="filenext_clear")])
        if self._user_settings.get("__global__", {}).get("filenext_api_key"):
            rows.append([InlineKeyboardButton("🗑 Remove bot-saved FileNext key", callback_data="filenext_key_clear")])
        api_status = "Configured (key hidden)" if self.filenext_uploader.configured() else "Missing — add key here or set FILENEXT_API_KEY in env"
        body = (
            "📤 **UPLOAD & DELIVERY SETTINGS**\n\n"
            f"**Default destination:** {self.upload_destination.upper()}\n"
            f"**Telegram video channel:** {telegram_channel}\n"
            f"**FileNext API:** {api_status}\n"
            f"**FileNext link channel:** {filenext_channel}\n"
            "Add or change the API key here, or provide FILENEXT_API_KEY through the environment. "
            "A bot-saved key takes priority; removing it falls back to the environment key.\n\n"
            "Telegram sends the video to your Telegram channel. FileNext uploads the MP4 and posts "
            "its share link to the FileNext link channel (or the requesting chat). Both runs the two "
            "destinations in parallel. Add the bot as an administrator in configured channels."
        )
        markup = InlineKeyboardMarkup(rows)
        if edit:
            await message.edit_text(body, reply_markup=markup)
        else:
            await message.reply_text(body, reply_markup=markup)

    async def _handle_filenext_key_input(self, message, text: str) -> None:
        user_id = message.from_user.id
        if text.startswith("/"):
            self._pending_filenext_key.discard(user_id)
            return await message.reply_text("FileNext key setup cancelled.")
        api_key = text.strip()
        if len(api_key) < 8 or len(api_key) > 4096 or any(char.isspace() for char in api_key):
            return await message.reply_text("That key does not look valid. Send it again, or /cancel.")
        try:
            self._set_filenext_api_key(api_key)
            self._pending_filenext_key.discard(user_id)
            await message.reply_text(
                "✅ **FileNext API key saved.**\n"
                "The key is hidden in settings and included in configured Telegram state backups. "
                "You can now select FileNext or Both in /upload."
            )
            await self._show_upload_settings(message)
            try:
                await message.delete()
            except Exception:  # noqa: BLE001 - message deletion is best-effort
                log.debug("Could not delete the private message containing the FileNext key.")
        except Exception:
            self._pending_filenext_key.discard(user_id)
            log.exception("Could not save FileNext API key")
            await message.reply_text("❌ Could not save the FileNext API key. Try again.")

    async def _handle_filenext_channel_input(self, message, text: str) -> None:
        user_id = message.from_user.id
        if text.startswith("/"):
            return await message.reply_text("Send a channel ID/username or /cancel.")
        forwarded_chat = getattr(message, "forward_from_chat", None)
        chat_id = getattr(forwarded_chat, "id", None)
        if chat_id is None:
            value = text.strip()
            if not (value.startswith("@") or value.lstrip("-").isdigit()):
                return await message.reply_text("Send a numeric channel ID or @username, or /cancel.")
            chat_id = int(value) if value.lstrip("-").isdigit() else value
        try:
            chat = await self.app.get_chat(chat_id)
            me = await self.app.get_me()
            member = await self.app.get_chat_member(chat.id, me.id)
            status = str(getattr(member, "status", "")).lower()
            privileges = getattr(member, "privileges", None)
            can_post = getattr(member, "can_post_messages", None)
            if can_post is None and privileges is not None:
                can_post = getattr(privileges, "can_post_messages", None)
            if status not in {"administrator", "creator", "chatmemberstatus.administrator", "chatmemberstatus.owner", "chatmemberstatus.creator"} or can_post is False:
                return await message.reply_text("⚠️ The bot needs channel administrator status and permission to post.")
            resolved_id = int(chat.id)
            self._set_filenext_chat_id(resolved_id)
            self._pending_filenext_channel.discard(user_id)
            title = getattr(chat, "title", None) or getattr(chat, "username", None) or str(resolved_id)
            await message.reply_text(f"✅ **FileNext link channel saved**\n\n📣 {title}\n🆔 {resolved_id}")
            await self._show_upload_settings(message)
        except Exception as exc:
            log.exception("Could not validate FileNext link channel")
            await message.reply_text(
                f"❌ Could not access or validate that channel ({type(exc).__name__}). "
                "Check that the bot is an admin and try again."
            )

    async def _handle_upload_channel_input(self, message, text: str) -> None:
        user_id = message.from_user.id
        if text.startswith("/"):
            return await message.reply_text("Send a channel ID/username or /cancel.")
        forwarded_chat = getattr(message, "forward_from_chat", None)
        chat_id = getattr(forwarded_chat, "id", None)
        if chat_id is None:
            value = text.strip()
            if not (value.startswith("@") or value.lstrip("-").isdigit()):
                return await message.reply_text("Send a numeric channel ID or @username, or /cancel.")
            chat_id = int(value) if value.lstrip("-").isdigit() else value
        try:
            chat = await self.app.get_chat(chat_id)
            me = await self.app.get_me()
            member = await self.app.get_chat_member(chat.id, me.id)
            status = str(getattr(member, "status", "")).lower()
            privileges = getattr(member, "privileges", None)
            can_post = getattr(member, "can_post_messages", None)
            if can_post is None and privileges is not None:
                can_post = getattr(privileges, "can_post_messages", None)
            if status not in {"administrator", "creator", "chatmemberstatus.administrator", "chatmemberstatus.owner", "chatmemberstatus.creator"} or can_post is False:
                return await message.reply_text(
                    "⚠️ The bot needs channel administrator status and permission to post. "
                    "Update its channel permissions, then try again."
                )
            resolved_id = int(chat.id)
            self._set_upload_chat_id(resolved_id)
            self._pending_upload_channel.discard(user_id)
            title = getattr(chat, "title", None) or getattr(chat, "username", None) or str(resolved_id)
            await message.reply_text(
                f"✅ **Upload channel saved**\n\n📣 {title}\n🆔 {resolved_id}\n\n"
                "All new uploads and automatic scans will use this channel."
            )
            await self._show_upload_settings(message)
        except Exception as exc:
            log.exception("Could not validate upload channel")
            await message.reply_text(
                f"❌ Could not access or validate that channel ({type(exc).__name__}). "
                "Check that the bot is an admin and try again."
            )

    async def _enqueue_job(
        self,
        video: Video,
        quality: VideoQuality,
        *,
        chat_id: int | str,
        batch_id: str | None = None,
    ) -> tuple[Job, bool]:
        payload = self._video_payload(video, quality)
        if batch_id:
            payload["batch_id"] = batch_id
        identity = video.video_id or video.url
        job, created = await asyncio.to_thread(
            self.job_store.enqueue,
            kind="download_upload",
            source=video.url,
            dedupe_key=f"{video.site}:{identity}",
            content_key=media_identity_key(video.content_identity),
            payload={"chat_id": chat_id, **payload},
            max_attempts=3,
        )
        if created:
            self._queue_wakeup.set()
        return job, created

    async def _enqueue_download(self, message, video: Video, quality: VideoQuality) -> None:
        if not self._has_delivery_destination():
            return await message.reply_text("⚙️ Configure the selected upload destination in /upload first.")
        job, created = await self._enqueue_job(
            video,
            quality,
            chat_id=message.chat.id,
        )
        if not created:
            return await message.reply_text(
                f"♻️ This video is already **{job.status}** in the queue. Job ID: #{job.id}"
            )
        await message.reply_text(f"✅ Added to download queue as job #{job.id}. Monitor it on the web dashboard.")

    async def _run_queue_job(
        self, job: Job, *, upload_gate: asyncio.Event, download_ready: asyncio.Event
    ) -> None:
        batch = None
        self._job_tasks[job.id] = asyncio.current_task()
        try:
            video, quality = self._restore_job_media(job.payload)
            batch_id = job.payload.get("batch_id")
            batch = self._batch_runs.get(batch_id) if batch_id else None
            if batch:
                batch["current"] = video.title
                await self._edit_batch_status(batch, active=True)
            dashboard_chat_id = job.payload["chat_id"]
            status = await self._ensure_queue_dashboard(dashboard_chat_id)
            await self._download_and_upload(
                status, video, quality, reply=False, batch_info=batch,
                upload_gate=upload_gate, download_ready=download_ready,
                dashboard_chat_id=dashboard_chat_id,
            )
            await asyncio.to_thread(self.job_store.set_status, job.id, "completed")
            dashboard_state = self._queue_dashboards.get(str(dashboard_chat_id))
            if dashboard_state is not None:
                dashboard_state["completed"] += 1
            await self._update_queue_dashboard(dashboard_chat_id)
            if batch:
                batch["completed"] += 1
                batch["current"] = None
                await self._edit_batch_status(batch)
            log.info("Queue job %s completed: %s", job.id, video.url)
        except asyncio.CancelledError:
            if job.id in self._dashboard_pause_job_ids:
                self._dashboard_pause_job_ids.discard(job.id)
                await asyncio.to_thread(self.job_store.requeue_paused, job.id)
                self._queue_wakeup.set()
                return
            if job.id in self._dashboard_cancel_job_ids:
                self._dashboard_cancel_job_ids.discard(job.id)
                await asyncio.to_thread(self.job_store.set_status, job.id, "cancelled", error="Cancelled from dashboard")
                return
            if self._cancel_current_job:
                await asyncio.to_thread(
                    self.job_store.set_status, job.id, "cancelled",
                    error="Cancelled by /cancel",
                )
                log.info("Queue job %s cancelled by global command", job.id)
                return
            if self._queue_worker_shutdown:
                await asyncio.to_thread(
                    self.job_store.set_status, job.id, "queued",
                    error="Worker stopped; job will resume after restart",
                )
                raise
            error = "Transfer operation was cancelled unexpectedly"
            if job.attempts < job.max_attempts:
                await asyncio.to_thread(self.job_store.set_status, job.id, "queued", error=error)
                log.warning("Queue job %s cancelled by transfer; retrying", job.id)
                self._queue_wakeup.set()
            else:
                await asyncio.to_thread(self.job_store.set_status, job.id, "failed", error=error)
                log.error("Queue job %s exhausted retries after cancellation", job.id)
        except Exception as exc:
            log.exception("Queue job %s failed", job.id)
            if job.attempts < job.max_attempts:
                await asyncio.to_thread(
                    self.job_store.set_status, job.id, "queued",
                    error=f"{type(exc).__name__}: {str(exc)[:400]}",
                )
                delay = min(30, 2 ** job.attempts)
                log.warning("Retrying queue job %s in %ss", job.id, delay)
                await asyncio.sleep(delay)
                self._queue_wakeup.set()
            else:
                await asyncio.to_thread(
                    self.job_store.set_status, job.id, "failed",
                    error=f"{type(exc).__name__}: {str(exc)[:400]}",
                )
                dashboard_state = self._queue_dashboards.get(str(job.payload.get("chat_id")))
                if dashboard_state is not None:
                    dashboard_state["failed"] += 1
                await self._update_queue_dashboard(
                    job.payload["chat_id"], upload=f"❌ Failed: {type(exc).__name__}: {str(exc)[:140]}"
                )
                if batch:
                    batch["failed"] += 1
                    batch["current"] = None
                    await self._edit_batch_status(batch)
        finally:
            self._job_tasks.pop(job.id, None)
            download_ready.set()

    async def _process_queue(self) -> None:
        current_task = None
        self._prefetch_job_task = None
        try:
            while True:
                if self._dashboard_paused:
                    self._queue_wakeup.clear()
                    try:
                        await asyncio.wait_for(self._queue_wakeup.wait(), timeout=3.0)
                    except TimeoutError:
                        pass
                    continue
                if current_task is None:
                    async with self._queue_claim_lock:
                        job = await asyncio.to_thread(self.job_store.claim_next)
                    if job is None:
                        self._queue_wakeup.clear()
                        try:
                            await asyncio.wait_for(self._queue_wakeup.wait(), timeout=3.0)
                        except TimeoutError:
                            pass
                        continue
                    gate = asyncio.Event()
                    gate.set()
                    ready = asyncio.Event()
                    self._active_job_id = job.id
                    current_task = asyncio.create_task(
                        self._run_queue_job(job, upload_gate=gate, download_ready=ready),
                        name=f"missav-job-{job.id}",
                    )
                    await ready.wait()
                    if current_task.done():
                        await current_task
                        current_task = None
                        self._active_job_id = None
                        continue

                # Keep exactly one next video downloading/prepared while the
                # current video uploads. Its upload gate stays closed until
                # every destination for the current video has finished.
                async with self._queue_claim_lock:
                    next_job = await asyncio.to_thread(self.job_store.claim_next)
                if next_job is None:
                    if current_task.done():
                        await current_task
                        current_task = None
                        self._active_job_id = None
                        continue
                    self._queue_wakeup.clear()
                    try:
                        await asyncio.wait_for(self._queue_wakeup.wait(), timeout=1.0)
                    except TimeoutError:
                        pass
                    continue

                next_gate = asyncio.Event()
                next_ready = asyncio.Event()
                self._active_job_id = next_job.id
                next_task = asyncio.create_task(
                    self._run_queue_job(
                        next_job, upload_gate=next_gate, download_ready=next_ready
                    ),
                    name=f"missav-prefetch-{next_job.id}",
                )
                self._prefetch_job_task = next_task
                await next_ready.wait()
                await current_task
                current_task = next_task
                self._prefetch_job_task = None
                next_gate.set()
                self._active_job_id = next_job.id
                if current_task.done():
                    await current_task
                    current_task = None
                    self._active_job_id = None
        except asyncio.CancelledError:
            children = [
                task for task in (current_task, self._prefetch_job_task)
                if task is not None
            ]
            self._prefetch_job_task = None
            for task in children:
                if not task.done():
                    task.cancel()
            if children:
                await asyncio.gather(*children, return_exceptions=True)
            self._active_job_id = None
            if self._cancel_current_job:
                self._cancel_current_job = False
                self._queue_wakeup.set()
                return
            raise
    async def _edit_batch_status(self, batch: dict, *, active: bool = False) -> None:
        # Queue progress is consolidated into the single universal dashboard.
        return
        total = batch["total"]
        completed = batch["completed"]
        failed = batch["failed"]
        finished = completed + failed
        if active and batch.get("current"):
            text = (
                f"📦 **BULK DOWNLOAD** · {finished}/{total} finished\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🎬 Now processing: {batch['current']}\n"
                f"✅ Completed: {completed}   ❌ Failed: {failed}\n"
                f"⏳ Remaining: {max(0, total - finished)}"
            )
        elif batch.get("producer_done") and finished >= total:
            text = (
                f"🏁 **BULK COMPLETE**\n━━━━━━━━━━━━━━━━━━\n"
                f"📚 Total queued: {total}\n"
                f"✅ Successful: {completed}\n"
                f"❌ Failed: {failed}\n"
                f"♻️ Duplicates skipped: {batch['duplicates']}\n"
                f"⚠️ Could not add: {batch['queue_errors']}"
            )
        else:
            text = (
                f"📦 **BULK PROGRESS** · {finished}/{total} finished\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"✅ Completed: {completed}\n"
                f"❌ Failed: {failed}\n"
                f"⏳ Remaining: {max(0, total - finished)}"
                + (f"\n🎬 Next: {batch['current']}" if batch.get("current") else "")
                + ("\n🔎 Resolving more video links…" if not batch.get("producer_done") else "")
            )
        try:
            await self._edit_telegram_status(batch["status"], text, disable_web_page_preview=True)
        except Exception as exc:  # noqa: BLE001 - status edits are best-effort
            log.debug("Bulk progress edit skipped: %s", exc)
        if batch.get("producer_done") and finished >= total:
            for key, value in list(self._batch_runs.items()):
                if value is batch:
                    self._batch_runs.pop(key, None)
                    break

    async def _download_and_upload(
        self, message, video: Video, quality, *,
        reply: bool = True, batch_info: dict | None = None,
        upload_gate: asyncio.Event | None = None,
        download_ready: asyncio.Event | None = None,
        dashboard_chat_id: int | str | None = None,
    ) -> None:
        destination = self.upload_destination
        if not self._has_delivery_destination():
            error = "The selected upload destination is not configured. Open /upload to finish setup."
            if not reply:
                raise RuntimeError(error)
            await message.reply_text(f"⚙️ {error}")
            return
        if destination in {"telegram", "both"} and self.upload_chat_id is None:
            error = "Set the Telegram video channel in /upload."
            if not reply:
                raise RuntimeError(error)
            await message.reply_text(f"⚙️ {error}")
            return
        if destination in {"filenext", "both"} and not self.filenext_uploader.configured():
            error = "Add the FileNext API key in /upload or set FILENEXT_API_KEY in the environment."
            if not reply:
                raise RuntimeError(error)
            await message.reply_text(f"⚙️ {error}")
            return
        telegram_chat_id = self.upload_chat_id
        file_next_chat_id = (
            self.filenext_chat_id or dashboard_chat_id
            or getattr(getattr(message, "chat", None), "id", None)
        )
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", video.title).strip("._")[:90] or "video"
        target = self.download_dir / f"{safe_name}_{uuid.uuid4().hex[:6]}.mp4"
        thumbnail_path = target.with_suffix(".thumb.jpg")
        filenext_thumbnail_path = target.with_suffix(".filenext-thumb.jpg")
        status = await message.reply_text(
            f"📥 DOWNLOAD QUEUED\n{video.title}\n🌐 {video.site.upper()} · {quality.label}"
        ) if reply else message
        last_edit = 0.0

        def progress_bar(percent: float, width: int = 12) -> str:
            filled = max(0, min(width, int(percent / 100 * width)))
            return "▰" * filled + "▱" * (width - filled)

        def format_eta(seconds: float | None) -> str:
            if seconds is None or seconds < 0:
                return "Calculating…"
            seconds = int(seconds)
            if seconds >= 3600:
                return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"
            return f"{seconds // 60:02d}:{seconds % 60:02d}"

        def transfer_line(current: int, total: int, started_at: float) -> str:
            percent = current * 100 / total if total else 0.0
            elapsed = max(0.001, time.monotonic() - started_at)
            speed = current / elapsed if current > 0 else 0.0
            remaining = max(0, total - current) / speed if speed > 0 and total else None
            return (
                f"⬆️ **{percent:.1f}%** {progress_bar(percent)}\n"
                f"📦 {current / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MiB"
                f"  ·  ⚡ {speed / (1024 * 1024):.2f} MiB/s\n"
                f"⏱ ETA **{format_eta(remaining)}**"
            )

        async def edit_status(text, *, force: bool = False) -> None:
            nonlocal last_edit
            rendered = text() if callable(text) else text
            self._dashboard_activity = rendered[:4000]
            if dashboard_chat_id is not None:
                if (
                    "UPLOAD CENTER" in rendered or "TELEGRAM" in rendered
                    or "FILENEXT" in rendered or "DELIVERY COMPLETE" in rendered
                    or "TRANSFER FAILED" in rendered
                ):
                    await self._update_queue_dashboard(
                        dashboard_chat_id, upload=rendered, force=False
                    )
                else:
                    await self._update_queue_dashboard(
                        dashboard_chat_id, download=rendered, force=False
                    )
                return
            return  # Routine transfer progress is web-dashboard-only.
            elapsed = time.monotonic() - last_edit
            if elapsed < 30.0 and not force:
                return
            if elapsed < 30.0 and force:
                await asyncio.sleep(30.0 - elapsed)
            try:
                await self._edit_telegram_status(status, rendered, disable_web_page_preview=True)
                last_edit = time.monotonic()
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "FloodWait":
                    self._record_telegram_flood_wait(exc, action="progress update")
                    return
                log.debug("Status edit skipped (rate limit or unchanged message): %s", exc)

        upload_states = {
            "Telegram": "⏳ Waiting",
            "FileNext": "⏳ Waiting",
        }

        def render_upload_status() -> str:
            lines = [
                "📤 **UPLOAD CENTER**  ·  `LIVE`",
                *(
                    [f"📦 **BULK** · {batch_info['completed'] + batch_info['failed']}/{batch_info['total']} finished"]
                    if batch_info else []
                ),
                "━━━━━━━━━━━━━━━━━━━━",
                f"🎬 {video.title}",
                f"🎞 {resolution}   ·   ⏱ {duration_text}",
                f"💾 {size_text}",
                "━━━━━━━━━━━━━━━━━━━━",
            ]
            if destination in {"telegram", "both"}:
                lines.extend([
                    "📱 **TELEGRAM**",
                    upload_states["Telegram"],
                ])
            if destination in {"filenext", "both"}:
                if destination == "both":
                    lines.append("")
                lines.extend([
                    "☁️ **FILENEXT**",
                    upload_states["FileNext"],
                ])
            lines.append("━━━━━━━━━━━━━━━━━━━━")
            return "\n".join(lines)

        async def update_upload_status(service: str, state: str, *, force: bool = False) -> None:
            upload_states[service] = state
            await edit_status(render_upload_status, force=force)

        try:
            await edit_status(
                f"📥 DOWNLOADING\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🎬 {video.title}\n"
                f"🌐 Site: {video.site.upper()}\n"
                f"🎞 Quality: {quality.label}\n"
                f"⏳ Preparing connection…",
                force=True,
            )

            async def download_progress(event):
                pct = event.percent if event.percent is not None else 0.0
                speed = event.speed_bytes_per_second
                speed_mib = speed / (1024 * 1024)
                eta = (
                    max(0, event.total_bytes - event.downloaded_bytes) / speed
                    if event.total_bytes and speed > 0 else None
                )
                total_text = (
                    f"{event.total_bytes / (1024 * 1024):.1f} MiB"
                    if event.total_bytes else "unknown"
                )
                eta_text = f"{int(eta // 60):02d}:{int(eta % 60):02d}" if eta is not None else "—"
                await edit_status(
                    f"📥 DOWNLOADING · {pct:.1f}%\n"
                    f"{progress_bar(pct)}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎬 {video.title}\n"
                    f"🌐 {video.site.upper()} · {quality.label}\n"
                    f"📦 {event.downloaded_bytes / (1024 * 1024):.1f} / {total_text}\n"
                    f"⚡ {speed_mib:.2f} MiB/s\n"
                    f"⏱ ETA: {eta_text}"
                )

            result = await self.registry.get(video.site).download_quality(
                video, quality, target, progress=download_progress
            )
            await edit_status(
                f"✅ DOWNLOAD COMPLETE\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🎬 {video.title}\n"
                f"📦 {result.size_bytes / (1024 * 1024):.2f} MiB\n"
                f"🔎 Inspecting video metadata with ffprobe…",
                force=True,
            )

            from missav.core.media_info import (
                prepare_filenext_thumbnail,
                prepare_streamable_mp4,
                prepare_website_thumbnail,
                probe_video,
            )

            # Put the MP4 index (moov atom) at the front so Telegram can stream it.
            await prepare_streamable_mp4(target)
            # Telegram delivery requires the website poster; FileNext can fall back
            # to a normal share-link preview when a source does not expose one.
            if not video.thumbnail and destination in {"telegram", "both"}:
                raise RuntimeError(
                    "The website post thumbnail was not found; refusing to upload "
                    "a Telegram video with an automatically generated frame thumbnail."
                )
            if video.thumbnail:
                try:
                    thumbnail_response = await self.http.get(
                        video.thumbnail,
                        headers={"Referer": video.url},
                    )
                    # Some image CDNs label valid image bytes as application/octet-stream.
                    if destination in {"telegram", "both"}:
                        await prepare_website_thumbnail(thumbnail_response.content, thumbnail_path)
                        if not thumbnail_path.exists() or thumbnail_path.stat().st_size == 0:
                            raise RuntimeError("The website post thumbnail could not be prepared.")
                    if destination in {"filenext", "both"}:
                        try:
                            await prepare_filenext_thumbnail(
                                thumbnail_response.content,
                                filenext_thumbnail_path,
                            )
                        except Exception:
                            log.exception("Could not prepare the high-resolution FileNext poster; using link preview fallback")
                except Exception:
                    if destination in {"telegram", "both"}:
                        raise
                    log.exception("FileNext-only delivery will continue without a poster thumbnail")
            media = await probe_video(target)
            duration = int(media["duration_seconds"])
            width = int(media["width"])
            height = int(media["height"])
            size_bytes = int(media["size_bytes"])
            resolution = f"{width}×{height}"
            duration_text = f"{duration // 3600:02d}:{(duration % 3600) // 60:02d}:{duration % 60:02d}" if duration >= 3600 else f"{duration // 60:02d}:{duration % 60:02d}"
            size_text = f"{size_bytes / (1024 * 1024):.2f} MiB"

            thumb_arg = str(thumbnail_path) if thumbnail_path.exists() else None
            filenext_thumb_arg = str(filenext_thumbnail_path) if filenext_thumbnail_path.exists() else None

            if download_ready is not None:
                download_ready.set()
            if upload_gate is not None:
                await upload_gate.wait()

            outcomes: list[str] = []
            failures: list[str] = []

            async def upload_telegram() -> None:
                await update_upload_status("Telegram", "⏳ Preparing upload…", force=True)
                telegram_started_at = time.monotonic()

                async def upload_progress(current, total, _progress_message):
                    await update_upload_status(
                        "Telegram",
                        transfer_line(current, total, telegram_started_at),
                    )

                await self._send_video_with_bot_client(
                    chat_id=telegram_chat_id,
                    video=str(target),
                    caption=video.title,
                    duration=duration,
                    width=width,
                    height=height,
                    thumb=thumb_arg,
                    file_name=f"{safe_name}.mp4",
                    supports_streaming=True,
                    progress=upload_progress,
                    progress_args=(status,),
                )
                outcomes.append("Telegram")
                await update_upload_status("Telegram", "✅ Upload complete")

            async def upload_filenext() -> None:
                if file_next_chat_id is None:
                    raise RuntimeError("No chat is available for the FileNext share link. Set a FileNext link channel in /upload.")
                await update_upload_status("FileNext", "⏳ Preparing resumable upload…", force=True)

                filenext_started_at = time.monotonic()

                async def file_next_progress(current: int, total: int) -> None:
                    await update_upload_status(
                        "FileNext",
                        transfer_line(current, total, filenext_started_at),
                    )

                result = await self.filenext_uploader.upload(
                    target,
                    name=f"{safe_name}.mp4",
                    on_progress=file_next_progress,
)
                share_url = result["share_url"]
                outcomes.append("FileNext")
                await update_upload_status("FileNext", "📨 Upload complete · posting link…", force=True)
                # WZGram/Pyrogram default Markdown parse mode renders the branded FileNext card.
                safe_caption_title = re.sub(r"([_*`\[\]])", r"\\\1", video.title)
                link_caption = (
                    "☁️ **[DEVX](https://t.me/lokidevx)** **· FILENEXT VIDEO**\n\n"
                    f"🎬 **{safe_caption_title}**\n"
                    f"⏱ {duration_text}\n\n"
                    f"🔗 {share_url}"
                )
                try:
                    if filenext_thumb_arg:
                        try:
                            await self.app.send_photo(
                                chat_id=file_next_chat_id,
                                photo=filenext_thumb_arg,
                                caption=link_caption,
                            )
                        except Exception:  # noqa: BLE001 - fall back to a text link if photo posting fails
                            await self.app.send_message(
                                chat_id=file_next_chat_id,
                                text=link_caption,
                                disable_web_page_preview=False,
                            )
                    else:
                        await self.app.send_message(
                            chat_id=file_next_chat_id,
                            text=link_caption,
                            disable_web_page_preview=False,
                        )
                except Exception as exc:
                    failures.append(f"FileNext link post failed: {type(exc).__name__}: {exc}")
                    await update_upload_status("FileNext", "⚠️ Uploaded · link post failed", force=True)
                    log.exception("FileNext upload succeeded but its Telegram share card could not be posted")
                else:
                    await update_upload_status("FileNext", "✅ Upload and link post complete", force=True)

            tasks = []
            task_services = []
            if destination in {"telegram", "both"}:
                tasks.append(upload_telegram())
                task_services.append("Telegram")
            if destination in {"filenext", "both"}:
                tasks.append(upload_filenext())
                task_services.append("FileNext")
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for service, result in zip(task_services, results):
                if isinstance(result, BaseException):
                    failures.append(f"{service}: {type(result).__name__}: {result}")
                    await update_upload_status(
                        service,
                        f"❌ Failed: {type(result).__name__}",
                        force=True,
                    )
                    log.error("%s delivery failed: %s", service, result)
            # Every selected destination is required. A partial delivery must
            # fail the queue job instead of being reported as completed.
            if failures:
                raise RuntimeError(
                    "Required delivery incomplete: " + " | ".join(failures)
                )
            if not outcomes:
                raise RuntimeError("No upload destination completed successfully.")
            delivery_text = "Delivered to " + " + ".join(outcomes)
            if not batch_info and dashboard_chat_id is None:
                await edit_status(
                    f"✅ DELIVERY COMPLETE\n━━━━━━━━━━━━━━━━━━\n🎬 {video.title}\n"
                    f"📐 {resolution} · {duration_text}\n📦 {size_text}\n"
                    f"🌐 {video.site.upper()} · {quality.label}\n📤 {delivery_text}",
                    force=True,
                )
        except asyncio.CancelledError:
            if download_ready is not None:
                download_ready.set()
            log.info("Download/upload cancelled: %s", video.url)
            try:
                if status is None:
                    raise RuntimeError("No Telegram status message is used in dashboard mode")
                await asyncio.wait_for(
                    status.edit_text(
                        f"🛑 DOWNLOAD / UPLOAD CANCELLED\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"🎬 {video.title}\n"
                        "Stopped by /cancel. Temporary files are being cleaned."
                    ),
                    timeout=3.0,
                )
            except Exception as exc:  # noqa: BLE001 - cancellation status update is best-effort
                log.debug("Could not update cancelled transfer status: %s", exc)
            raise
        except Exception as exc:
            if download_ready is not None:
                download_ready.set()
            log.exception("Download/upload failed")
            await edit_status(
                f"❌ TRANSFER FAILED\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🎬 {video.title}\n"
                f"⚠️ {type(exc).__name__}: {str(exc)[:500]}",
                force=True,
            )
            raise
        finally:
            if download_ready is not None:
                download_ready.set()
            target.unlink(missing_ok=True)
            thumbnail_path.unlink(missing_ok=True)
            filenext_thumbnail_path.unlink(missing_ok=True)

    async def _discover_model_profiles(self, site: str) -> list[tuple[str, str]]:
        adapter = self.registry.get(site)
        base_url = adapter.base_url.rstrip("/") + "/"
        directory_url = urljoin(base_url, "models/")
        candidates = [directory_url]
        profiles: dict[str, str] = {}
        visited: set[str] = set()

        for _ in range(40):
            if not candidates:
                break
            page_url = candidates.pop(0)
            if page_url in visited:
                continue
            visited.add(page_url)
            response = await adapter.http.get(page_url)
            for profile_url, label in extract_model_profiles(
                response.text, str(response.url), site
            ):
                profiles.setdefault(profile_url, label)

            next_url = None
            if site == "1porn":
                next_url = adapter._next_url(response.text, str(response.url))
            else:
                soup = BeautifulSoup(response.text, "html.parser")
                next_link = soup.select_one(
                    ".pagination.np-pager a[rel='next'], .pagination.np-pager .next a, a[rel~='next']"
                )
                if isinstance(next_link, Tag) and next_link.get("href"):
                    next_url = urljoin(str(response.url), str(next_link["href"]))
            if next_url and next_url not in visited:
                candidates.append(next_url)

        # Some templates expose model links on the home page but not in the directory index.
        if not profiles:
            response = await adapter.http.get(base_url)
            profiles.update(
                extract_model_profiles(response.text, str(response.url), site)
            )
        return list(profiles.items())

    @staticmethod
    def _quality_rank(quality: VideoQuality) -> int:
        match = re.search(r"(\d{3,4})\s*p", quality.label, re.IGNORECASE)
        return int(match.group(1)) if match else 0

    async def _edit_model_status(self, status, text: str) -> bool:
        """Treat Telegram's unchanged-message response as a harmless no-op."""
        try:
            await self._edit_telegram_status(status, text)
            return True
        except Exception as exc:
            if type(exc).__name__ == "MessageNotModified":
                return False
            raise

    async def _wait_for_model_jobs(self, job_ids: set[int], status, model_name: str) -> tuple[int, int]:
        completed = failed = 0
        pending = set(job_ids)
        last_update = 0.0
        while pending:
            for job_id in tuple(pending):
                job = await asyncio.to_thread(self.job_store.get, job_id)
                if job is None or job.status in {"completed", "failed", "cancelled"}:
                    pending.discard(job_id)
                    if job and job.status == "completed":
                        completed += 1
                    elif job:
                        failed += 1
            now = time.monotonic()
            if now - last_update >= 10:
                await self._edit_model_status(
                    status,
                    f"🎬 **MODEL IN PROGRESS**\n"
                    f"👤 {model_name}\n"
                    f"⏳ Waiting for Telegram queue\n"
                    f"✅ Completed: {completed} · ⏳ Remaining: {len(pending)} · ❌ Failed: {failed}\n"
                    "Use /dlstop to finish this model and stop before the next one."
                )
                last_update = now
            if pending:
                await asyncio.sleep(2)
        return completed, failed

    async def _run_random_models(self, message, site: str) -> None:
        status = None
        total_models = total_videos = total_failed = 0
        try:
            status = None
            if not self._has_delivery_destination():
                return await self._edit_model_status(status, "⚙️ Configure the selected upload destination in /upload first.")
            models = await self._discover_model_profiles(site)
            if not models:
                return await self._edit_model_status(status, 
                    f"❌ No model profiles were discovered from {self.registry.get(site).base_url}models/."
                )
            random.shuffle(models)
            await self._edit_model_status(status, 
                f"🎲 **{site.upper()} MODEL RUN**\n"
                f"👥 Discovered: {len(models)} profiles\n"
                "Order randomized. Each model’s videos will finish uploading before the next model starts."
            )

            for model_index, (model_url, model_name) in enumerate(models, 1):
                if self._model_run_stop.is_set():
                    break
                page_url = model_url
                visited_pages: set[str] = set()
                seen_videos: set[str] = set()
                model_job_ids: set[int] = set()
                model_errors = 0
                page_count = 0
                while page_url and page_url not in visited_pages and page_count < 100:
                    visited_pages.add(page_url)
                    page_count += 1
                    page = await self.registry.get(site).list_page(page_url)
                    cards = []
                    for card in page.items:
                        identity = card.video_id or card.url
                        if identity in seen_videos:
                            continue
                        seen_videos.add(identity)
                        cards.append(card)

                    semaphore = asyncio.Semaphore(
                        max(1, min(12, int(os.getenv("METADATA_RESOLVER_WORKERS", "4"))))
                    )

                    async def resolve_model_card(
                        card,
                        *,
                        _semaphore=semaphore,
                        _job_ids=model_job_ids,
                        _site=site,
                        _chat_id=message.chat.id,
                    ) -> None:
                        nonlocal model_errors
                        try:
                            async with _semaphore:
                                detail = await self.registry.get(_site).get_video(card.url)
                            if not detail.qualities:
                                model_errors += 1
                                return
                            quality = max(detail.qualities, key=self._quality_rank)
                            job, _created = await self._enqueue_job(
                                detail,
                                quality,
                                chat_id=_chat_id,
                            )
                            _job_ids.add(job.id)
                        except Exception:
                            model_errors += 1
                            log.exception("Random model run could not queue %s", card.url)

                    # Resolve this listing page concurrently. Each completed
                    # detail is enqueued immediately, so the queue worker can
                    # download it while remaining links/pages are still loading.
                    await asyncio.gather(*(resolve_model_card(card) for card in cards))
                    page_url = page.next_url

                total_models += 1
                queued_count = len(model_job_ids)
                if model_job_ids:
                    completed, failed = await self._wait_for_model_jobs(
                        model_job_ids, status, model_name
                    )
                    total_videos += completed
                    total_failed += failed
                total_failed += model_errors
                await self._edit_model_status(status, 
                    f"{'🛑' if self._model_run_stop.is_set() else '✅'} **MODEL FINISHED · {model_index}/{len(models)}**\n"
                    f"👤 {model_name}\n"
                    f"📚 Pages scanned: {page_count} · Videos found: {len(seen_videos)}\n"
                    f"📥 Jobs tracked: {queued_count} · ❌ Model errors: {model_errors}\n"
                    f"📊 Completed uploads: {total_videos} · Total errors: {total_failed}"
                )
                if self._model_run_stop.is_set():
                    break

            ending = "Stopped after current model." if self._model_run_stop.is_set() else "All discovered models processed."
            await self._edit_model_status(status, 
                f"🏁 **{site.upper()} RANDOM-MODEL RUN FINISHED**\n"
                f"👥 Models processed: {total_models}/{len(models)}\n"
                f"✅ Completed uploads: {total_videos}\n"
                f"❌ Failed or skipped: {total_failed}\n"
                f"ℹ️ {ending}"
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("Random model run failed for %s", site)
            if status is not None:
                await self._edit_model_status(status, f"❌ Random-model run failed: {type(exc).__name__}: {str(exc)[:350]}")
        finally:
            self._model_run_stop.clear()

    async def _auto_scanner_loop(self) -> None:
        interval_seconds = 15 * 60
        while True:
            try:
                enabled = await asyncio.to_thread(self.job_store.automation_enabled)
                if enabled and self._has_delivery_destination():
                    watches = await asyncio.to_thread(
                        self.job_store.due_watches,
                        interval_seconds=interval_seconds,
                        limit=30,
                    )
                    for watch in watches:
                        try:
                            added, duplicates, errors, cursor, baseline_ready = await self._scan_watch(watch)
                            await asyncio.to_thread(
                                self.job_store.mark_watch_scanned,
                                watch.id,
                                cursor_url=cursor,
                            )
                            if baseline_ready:
                                await asyncio.to_thread(
                                    self.job_store.complete_watch_baseline, watch.id
                                )
                                await self._send_telegram_status_message(
                                    chat_id=watch.owner_id,
                                    text=(
                                        f"✅ **WATCH BASELINE READY · PAGE #{watch.id}**\n"
                                        "Existing videos have been recorded. Future new uploads "
                                        "will enter the download queue automatically."
                                    ),
                                )
                            elif added or errors:
                                await self._send_telegram_status_message(
                                    chat_id=watch.owner_id,
                                    text=(
                                        f"🤖 **AUTO SCAN · PAGE #{watch.id}**\n"
                                        f"➕ New videos queued: {added}\n"
                                        f"♻️ Already known: {duplicates}\n"
                                        f"⚠️ Could not inspect: {errors}\n"
                                        "Use /queue to monitor downloads."
                                    ),
                                )
                        except Exception:
                            log.exception("Automatic scan failed for watch #%s", watch.id)
                            await asyncio.to_thread(
                                self.job_store.mark_watch_scanned,
                                watch.id,
                                cursor_url=watch.cursor_url,
                            )
                elif enabled and not self._has_delivery_destination():
                    log.warning("Auto scanner is enabled but the selected delivery destination is not configured")
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Auto scanner cycle failed")

            self._scanner_wakeup.clear()
            try:
                await asyncio.wait_for(self._scanner_wakeup.wait(), timeout=60.0)
            except TimeoutError:
                pass

    async def _scan_watch(self, watch) -> tuple[int, int, int, str | None, bool]:
        adapter = self.registry.get(watch.site)
        root = await adapter.list_page(watch.url)
        pages = [root]
        next_url = watch.cursor_url or root.next_url
        if next_url and next_url != watch.url:
            second = await adapter.list_page(next_url)
            pages.append(second)
            cursor = second.next_url
        else:
            cursor = None

        videos = []
        seen = set()
        for page in pages:
            for video in page.items:
                identity = video.video_id or video.url
                if identity not in seen:
                    seen.add(identity)
                    videos.append(video)

        # First walk the saved page's pagination to establish a baseline.
        # This prevents enabling auto mode from downloading the entire old catalog.
        if not watch.baseline_complete:
            keys = [video.video_id or video.url for video in videos]
            await asyncio.to_thread(
                self.job_store.mark_watch_videos_seen,
                watch.id,
                keys,
            )
            baseline_ready = cursor is None
            return 0, 0, 0, cursor, baseline_ready

        added = duplicates = errors = 0
        for card in videos:
            identity = card.video_id or card.url
            try:
                already_seen = await asyncio.to_thread(
                    self.job_store.is_watch_video_seen,
                    watch.id,
                    identity,
                )
                if already_seen:
                    duplicates += 1
                    continue
                detail = await adapter.get_video(card.url)
                if not detail.qualities:
                    errors += 1
                    continue

                def quality_rank(item):
                    match = re.search(r"(\\d{3,4})\\s*p", item.label, re.IGNORECASE)
                    return int(match.group(1)) if match else 0

                quality = max(detail.qualities, key=quality_rank)
                _job, created = await self._enqueue_job(
                    detail,
                    quality,
                    chat_id=watch.owner_id,
                )
                await asyncio.to_thread(
                    self.job_store.mark_watch_video_seen,
                    watch.id,
                    identity,
                )
                if created:
                    added += 1
                else:
                    duplicates += 1
            except Exception:
                errors += 1
                log.exception("Auto scanner could not inspect video %s", card.url)
        return added, duplicates, errors, cursor, False

    async def run(self) -> None:
        started = False
        try:
            start_timeout = max(15.0, float(os.getenv("TELEGRAM_START_TIMEOUT", "120")))
            log.info("Starting Telegram bot connection (timeout: %.0fs)...", start_timeout)
            try:
                await asyncio.wait_for(self.app.start(), timeout=start_timeout)
            except TimeoutError as exc:
                raise RuntimeError(
                    f"Telegram connection did not finish within {start_timeout:.0f}s. "
                    "Check BOT_TOKEN, API_ID, API_HASH and Colab network access."
                ) from exc
            started = True
            log.info("Telegram bot connection established.")
            log.info("Starting local dashboard and Cloudflare Quick Tunnel...")
            await self.dashboard_host.start()
            log.info("Dashboard startup sequence finished.")
            try:
                await self.app.set_bot_commands([
                    BotCommand("start", "Open the main menu"),
                    BotCommand("help", "Show bot help"),
                    BotCommand("commands", "List all bot commands"),
                    BotCommand("dashboard", "Get the current dashboard URL (owner only)"),
                    BotCommand("pause", "Pause starting new queued downloads"),
                    BotCommand("resume", "Resume the download queue"),
                    BotCommand("sites", "List available websites"),
                    BotCommand("site", "Set your default search site"),
                    BotCommand("upload", "Configure Telegram/FileNext/Both delivery"),
                    BotCommand("queue", "View download queue"),
                    BotCommand("watch", "Save a page: /watch URL"),
                    BotCommand("watches", "List saved pages"),
                    BotCommand("unwatch", "Remove a page: /unwatch ID"),
                    BotCommand("auto", "Automatic scanning: on/off/status"),
                    BotCommand("dl1p", "Random 1PORN model downloads"),
                    BotCommand("dlne", "Random Neporn model downloads"),
                    BotCommand("dlstop", "Stop the current model run"),
                    BotCommand("cancel", "Owner: cancel all active and queued jobs"),
                    BotCommand("cancelall", "Alias for /cancel"),
                ])
                log.info("Telegram command menu registered")
            except Exception:
                log.exception("Could not register Telegram command menu")
            if self.backup_manager is not None:
                # Restore before recovering jobs or starting any worker/scanner.
                restored = await self.backup_manager.restore_latest()
                if restored:
                    # Apply any schema migrations introduced after the restored snapshot.
                    await asyncio.to_thread(self.job_store._initialize)
                self._user_settings = self._load_user_settings()
                self._load_global_delivery_settings()

            recovered = await asyncio.to_thread(self.job_store.recover_running)
            if recovered:
                log.info("Recovered %s interrupted queue job(s)", recovered)
            self._queue_worker_task = asyncio.create_task(
                self._process_queue(),
                name="missav-download-queue",
            )
            self._scanner_task = asyncio.create_task(
                self._auto_scanner_loop(),
                name="missav-auto-scanner",
            )
            if self.backup_manager is not None:
                await self.backup_manager.backup_now()
                self._backup_task = asyncio.create_task(
                    self.backup_manager.run(),
                    name="missav-telegram-backup",
                )
            log.info(
                "Missav bot started with download queue PAUSED; pending jobs are preserved. "
                "Use /resume or the dashboard to start them. sites=%s",
                ", ".join(self.registry.list_sites()),
            )
            await asyncio.Event().wait()
        finally:
            self._queue_worker_shutdown = True
            if self._model_run_task and not self._model_run_task.done():
                self._model_run_task.cancel()
                try:
                    await self._model_run_task
                except asyncio.CancelledError:
                    pass
            if self._scanner_task:
                self._scanner_task.cancel()
                try:
                    await self._scanner_task
                except asyncio.CancelledError:
                    pass
            if self._queue_dashboard_task:
                self._queue_dashboard_task.cancel()
                try:
                    await self._queue_dashboard_task
                except asyncio.CancelledError:
                    pass
            if self._queue_worker_task:
                self._queue_worker_task.cancel()
                try:
                    await self._queue_worker_task
                except asyncio.CancelledError:
                    pass
            if self._backup_task:
                self.backup_manager.stop()
                self._backup_task.cancel()
                try:
                    await self._backup_task
                except asyncio.CancelledError:
                    pass
            if started and self.backup_manager is not None:
                await self.backup_manager.backup_now()
            await self.dashboard_host.stop()
            if started:
                await self.app.stop()
            await self.http.aclose()
