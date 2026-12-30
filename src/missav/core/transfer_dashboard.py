"""Pure formatting for manually requested transfer dashboard snapshots."""
from __future__ import annotations

import html


def _safe(value, limit=160):
    text = " ".join(str(value or "—").split())[:limit]
    # Telegram's default parser accepts both Markdown and HTML.
    for char in ("\\", "*", "_", "`", "[", "]", "~"):
        text = text.replace(char, "\\" + char)
    return html.escape(text, quote=False)


def _progress_lines(transfer):
    current = max(0, int(transfer.get("current") or 0))
    total = max(0, int(transfer.get("total") or 0))
    speed = max(0.0, float(transfer.get("speed") or 0))
    if total:
        percent = min(100.0, current * 100 / total)
        filled = int(percent / 10)
        bar = "▰" * filled + "▱" * (10 - filled)
        if speed:
            remaining = int(max(0, total - current) / speed)
            eta = f"{remaining // 3600:02d}:{remaining // 60 % 60:02d}:{remaining % 60:02d}" if remaining >= 3600 else f"{remaining // 60:02d}:{remaining % 60:02d}"
        else:
            eta = "—"
        return [
            f"{bar} **{percent:.1f}%**",
            f"📦 {current / 1048576:.1f} / {total / 1048576:.1f} MiB",
            f"⚡ **{speed / 1048576:.2f} MiB/s**  ·  ⏱ {eta}",
        ]
    return [f"📦 {current / 1048576:.1f} MiB · total unknown",
            f"⚡ **{speed / 1048576:.2f} MiB/s**  ·  ⏱ —"]


def _transfer_lines(job, transfer, *, progress=True):
    lines = [f"🎬 {_safe(job.get('title'))}",
             f"#{_safe(job.get('job_id'), 20)} · {_safe(job.get('quality'), 35)} · {_safe(transfer.get('stage'), 50)}"]
    if progress:
        lines.extend(_progress_lines(transfer))
    return lines


def render_transfer_center(*, counts, transfers, queued, worker_online, notice=None, batch_stats=None):
    lines = [
        "⚡ **MISSAV · TRANSFER CENTER**",
        "━━━━━━━━━━━━━━━━━━━━",
        f"✅ Completed: **{counts.get('completed', 0)}**  ·  ❌ Failed: **{counts.get('failed', 0)}**",
        f"⏳ Queued: **{counts.get('queued', 0)}**  ·  ⚙️ Active: **{counts.get('running', 0)}**",
        f"🚫 Cancelled: {counts.get('cancelled', 0)}  ·  {'🟢 Online' if worker_online else '🔴 Offline'}",
    ]
    if notice:
        lines.extend(["", f"📌 {_safe(notice, 220)}"])

    if batch_stats:
        lines.extend([
            "━━━━━━━━━━━━━━━━━━━━", "🕷 **COLLECTION CRAWLER**",
            f"📍 {_safe(batch_stats.get('phase'))} · Pages: **{batch_stats.get('pages', 0)}**",
            f"🔎 Discovered: **{batch_stats.get('discovered', 0)}** · Added: **{batch_stats.get('queued', 0)}**",
            f"♻️ Skipped: {batch_stats.get('duplicates', 0) + batch_stats.get('repeated', 0)} · Errors: {batch_stats.get('errors', 0)}",
        ])
        if batch_stats.get("scan_error"):
            lines.append(f"⚠️ Pagination stopped: {_safe(batch_stats['scan_error'])}")

    if counts.get("running") and not transfers:
        lines.append("⚙️ Active job is preparing or retrying.")

    downloading = [job for job in transfers if job.get("download", {}).get("stage") in {"Preparing", "Downloading", "Preparing file"}]
    waiting = [job for job in transfers if job.get("download", {}).get("stage") == "Ready for upload" and not job.get("uploads")]
    lines.extend(["━━━━━━━━━━━━━━━━━━━━", "📥 **DOWNLOAD**"])
    if downloading:
        for job in downloading[:2]:
            lines.extend(_transfer_lines(job, job["download"]))
    else:
        lines.append("💤 No active download")
    for job in waiting[:2]:
        lines.append(f"✅ #{_safe(job.get('job_id'), 20)} · {_safe(job.get('title'), 100)} · Ready for upload")

    lines.extend(["━━━━━━━━━━━━━━━━━━━━", "📤 **UPLOAD**"])
    uploads = [(job, service, state) for job in transfers for service, state in job.get("uploads", {}).items()]
    if uploads:
        for job, service, state in uploads[:4]:
            lines.append(f"**{_safe(service, 30)}**")
            lines.extend(_transfer_lines(job, state))
    else:
        lines.append("💤 No active upload")

    if queued:
        lines.extend(["━━━━━━━━━━━━━━━━━━━━", "⏭ **NEXT IN QUEUE**"])
        for job in queued[:3]:
            lines.append(f"• #{_safe(job.get('id'), 20)} · {_safe(job.get('title'), 95)}")
    lines.extend(["━━━━━━━━━━━━━━━━━━━━", "🔄 Manual refresh only · /cancel to stop"])
    return "\n".join(lines)
