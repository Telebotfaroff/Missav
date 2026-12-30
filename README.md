# Multi-source Media Telegram Bot

[![Open in Google Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Telebotfaroff/Missav/blob/main/notebooks/Run_Media_Bot_Colab.ipynb)

Python-only Telegram search, page scanner, downloader and uploader using WZGram.

## Supported websites

- **Neporn** — search, video details, quality extraction and MP4 download.
- **1PORN** — search-form discovery, video listings, video details and MP4 quality extraction.

Each site has its own adapter. The bot does not register or query any other websites.

## Features

- Search all enabled websites with one query.
- Send an individual video URL to load its available qualities.
- Send a people, collection, category or listing URL to scan its media entries.
- Select an individual result or download all videos found on the scanned pages. Batch downloads let you choose a preferred quality, with automatic fallback per video.
- Parallel HTTP Range downloads with one aggregate progress callback; automatically falls back to sequential streaming when the origin does not advertise byte-range support.
- Neporn defaults: 16 workers with 8 MiB ranges. 1PORN defaults: 16 workers with 2 MiB ranges.
- Per-range retries, exact Content-Range/byte-count checks, atomic finalization and cleanup of incomplete files.
- Persistent SQLite job queue shared by individual and batch downloads.
- Duplicate protection uses source-scoped IDs/URLs by default. Cross-source deduplication is enabled only when an adapter supplies an explicit shared media identity; the core never guesses identity from titles, filenames or URL patterns.
- Automatic retries and recovery of interrupted jobs after a bot-process restart.
- Owner-only global cancellation interrupts an active download or Telegram upload, cancels queued/running jobs, stops model runs and pauses the watch scanner without deleting completed history.
- Scheduled watchlist scanning for saved Neporn and 1PORN pages; new videos enter the same queue. The scanner first builds a baseline of existing catalog entries so enabling auto mode does not enqueue the entire back-catalog.
- Scanner runs every 15 minutes, checks up to two pages per saved source per cycle, and persists its pagination cursor.
- Random model-directory runs for Neporn and 1PORN: profile order is shuffled, videos are queued one model at a time, and the workflow waits for that model's queued Telegram uploads to reach a terminal state before moving on. Source-scoped duplicate protection remains active.
- Download progress and Telegram upload through WZGram.
- Telegram status notifications are manual-only: no automatic queue dashboard, transfer progress, completion/failure alert or watch-scan summary is sent. Use `/queue` to request queue status; video uploads and FileNext share-link delivery remain enabled.
- FileNext upload using the same OpenFile API as BEGG: simple upload for small files, resumable multipart upload for larger files, signed-part URL refresh, retries and parallel part workers.
- Interactive `/upload` settings choose Telegram, FileNext or Both. FileNext share links are posted with the website thumbnail to a configurable link channel, or to the requesting chat when no link channel is set.
- Delivery destination, Telegram channel and FileNext link channel persist in `bot-settings.json` and are included in Telegram state backups.
- Optional owner allow-list using `OWNER_IDS`.
- Telegram-channel backup for `jobs.sqlite3` and `bot-settings.json`, with startup restore, 10-minute snapshots, checksum validation, fallback to up to 10 retained backups, and a final graceful-shutdown snapshot.

Page scanning automatically follows up to 10 consecutive listing pages, deduplicates video URLs, and then offers individual videos or a batch download. If more pages remain after the limit, the bot reports that the next page can be scanned separately.

## Setup

Python 3.11+ and FFmpeg/ffprobe (required for Telegram video metadata):

```bash
python -m venv .venv
source .venv/bin/activate
# Ubuntu / Colab: install ffprobe (provided by FFmpeg)
sudo apt-get update && sudo apt-get install -y ffmpeg
pip install -e ".[dev]"
cp .env.example .env
```

Set these required values in `.env`:

- `BOT_TOKEN` — token from BotFather.
- `API_ID` and `API_HASH` — Telegram API credentials from my.telegram.org.

Set `UPLOAD_CHAT_ID` to the Telegram video channel ID or username when using Telegram or Both delivery. Add the bot as an administrator there with permission to post messages.

For FileNext delivery, set `FILENEXT_API_KEY` in the environment, or leave it unset and add/change the key from `/upload` in Telegram. API-key management is restricted to IDs listed in `OWNER_IDS`; the bot-saved key is hidden in status messages, takes priority over the environment key, and is included in the configured Telegram state backup. Removing the bot-saved key falls back to the environment key. Optionally set `FILENEXT_CHAT_ID` to a channel where the bot should publish FileNext share links; otherwise links are sent to the requesting chat. Set `DEFAULT_UPLOAD_DESTINATION` to `telegram`, `filenext` or `both` (default: `telegram`). You can also change the destination and channels interactively with `/upload`. You may start with FileNext selected and add the API key later from the bot. FileNext uses `FILENEXT_PART_WORKERS=4` per file and `FILENEXT_TOTAL_PART_WORKERS=4` as the shared total part-upload cap. For Telegram bot uploads, `WZGRAM_UPLOAD_POOL_BOT` controls the number of media sessions; the Colab notebook sets it to `4` to reduce concurrent DC upload requests and improve stability. Increase it only after validating sustained uploads.

Optionally set `OWNER_IDS` to comma-separated Telegram user IDs to restrict bot usage. If blank, the bot is available to anyone who can message it.

For persistence across Colab runtime resets, create a **separate private Telegram channel** and set `BACKUP_CHAT_ID` to its channel ID. Add the bot as an administrator with permission to post and pin messages. The bot restores the newest valid pinned backup before starting its queue/scanner, uploads a new backup every 10 minutes, and keeps up to 10 backup messages in that channel. Each archive contains a consistent SQLite snapshot plus `bot-settings.json`; checksums and SQLite integrity are verified before restoring. If the newest archive is damaged, the bot tries retained backups. If no valid backup is available, it keeps the local database and starts without overwriting it. Keep the backup channel private because it contains your job history, watchlist and bot preferences.

Run:

```bash
python -m missav
```

## Main commands

- `/start` — bot home screen.
- `/help` — usage help.
- `/sites` — enabled sites.
- `/upload` — choose Telegram, FileNext or Both; configure or remove Telegram and FileNext link channels.
- `/queue` — queued, running, completed and failed jobs.
- `/notifications` — view the manual-only notification policy.
- `/dl1p` — discover model profiles on 1PORN, randomize their order, download every paginated video for one model, wait for its Telegram uploads to finish, then continue to the next model.
- `/dlne` — the same sequential random-model workflow for Neporn.
- `/dlstop` — stop the random-model run after the current model finishes.
- `/cancelall` — immediately cancel the active transfer and every queued/running job, stop random-model runs, and pause automatic scanning. Use `/auto on` to resume scheduled scanning.
- `/watch URL` — save a supported source listing page for scheduled scanning.
- `/watches` — list your saved pages.
- `/unwatch ID` — remove a saved page.
- `/auto on|off|status` — control scheduled scanning.

Send a search phrase to search all configured sources. Send a supported source URL to scan a page or load a media item.

## Project layout

```text
src/missav/
  __main__.py
  bot.py
  config.py
  core/                 shared HTTP, models, registry and downloader
  sites/neporn/         Neporn-specific parsing and download logic
  sites/oneporn/        1PORN-specific parsing and download logic
tests/
scripts/                retained live diagnostics and benchmarks
```

The existing live site diagnostics and bounded 1PORN speed benchmark are retained; they are not part of the bot runtime.

## Botnext deployment

The repository includes a root-level `bot.py` launcher for platforms whose ZIP
scanner only detects entry points at the project root. The launcher adds
`src/` to Python's import path and starts the same `missav` application entry
point used by Colab.

In Botnext, use the repository ZIP with these settings:

- Python: 3.12 (3.11+ is supported).
- Install step: use Botnext's detected Python dependency installation; `imageio-ffmpeg` is now a project dependency and supplies a bundled FFmpeg executable.
- The bot prefers system FFmpeg/ffprobe when present and otherwise uses the FFmpeg binary bundled with `imageio-ffmpeg`; metadata probing falls back to parsing FFmpeg output when ffprobe is unavailable.
- Start command: `python bot.py`.

Keep `bot.py`, `requirements.txt`, `pyproject.toml`, and `src/` at the
top level of the uploaded ZIP. Do not upload a ZIP that contains an extra
wrapping `Missav/` directory. Configure the required `BOT_TOKEN`, `API_ID`,
and `API_HASH` environment variables in Botnext. Configure upload and backup
channel IDs as needed. The bot also uses FFmpeg/ffprobe for video processing;
the Botnext runtime must provide those executables for video delivery features. The install step above installs them in the build environment.

## Google Colab

Open the notebook directly in Colab using the [Open in Google Colab](https://colab.research.google.com/github/Telebotfaroff/Missav/blob/main/notebooks/Run_Media_Bot_Colab.ipynb) link above, or open [`notebooks/Run_Media_Bot_Colab.ipynb`](notebooks/Run_Media_Bot_Colab.ipynb) manually. Run the setup cells once to clone `main`, install dependencies and enter Telegram credentials privately. Start the bot with the **Start bot** cell. To fetch the newest code later, run **Update bot from GitHub**; it pulls the latest `main`, updates the installed package and restarts only the bot process. Your Colab runtime and credentials stay in place, and downloaded files plus the SQLite job queue in `/content/missav-downloads` are preserved across bot-process restarts. To preserve the SQLite queue, saved-page watchlist and site preferences across a full runtime reset, enter a private backup channel ID in the credentials cell. The bot restores from that channel at startup and publishes backups every 10 minutes. The backup channel must be private, with the bot added as an administrator allowed to post and pin messages. You do not need to restart the Colab runtime. Keep the runtime connected while the bot is running; Colab is not an always-on host. Credentials are not saved in the notebook.

### Telegram FloodWait and deployment

Run only one instance for each bot token. On a persistent VPS or BotNext volume,
set `TELEGRAM_SESSION_DIR` to an absolute directory on that volume and retain
the existing `missav-bot.session` file there (move it only when the bot is
stopped). If unset, the current working directory is used, matching the old
session location. Keep the session private; never commit it.

The bot records Telegram FloodWait deadlines in that directory and waits
for the full requested duration before further guarded requests. Do not repeatedly
restart to clear a FloodWait. The single-instance lock protects processes sharing
the same filesystem/session directory; use one replica across different hosts.
Use a separate session directory for each different bot token.
A fresh ephemeral deployment cannot retain authorization or cooldown state
unless its session directory is mounted persistently.

Command registration is cached locally. Telegram backup restoration is attempted
automatically only if the local SQLite database was absent at startup; set
`TELEGRAM_RESTORE_ON_START=true` to request an explicit restore over local state.
Backups are periodic and unchanged snapshots skip Telegram requests.

If a restore fails, remote backup writes stay disabled across restarts until
you explicitly retry the restore; this avoids replacing an existing remote
snapshot with an empty or incomplete local database.


### Small-server defaults (3 GiB RAM)

The default profile uses 16 download range workers, 4 FileNext part workers,
4 WZGram upload sessions, 8 Telegram handlers and 3 metadata resolvers.
Range downloads use fixed workers and 256 KiB chunks; FileNext streams signed
parts from disk in 256 KiB chunks instead of loading entire parts into RAM.
FFmpeg uses two codec threads and one filter thread. Metadata responses are
limited to 16 MiB and transient inline-keyboard caches expire after two hours
or when full. Persistent queue and duplicate history remain in SQLite.

The queue checks host/container RAM before starting each job. Below 384 MiB
available it waits. Exactly one media job runs at a time: download and prepare,
FileNext upload and link post (if enabled), Telegram video and thumbnail (if
enabled), then delete temporary files before claiming the next queued job.
Category and model URL discovery can still run in the background; there is no
media prefetch or simultaneous upload to both destinations.
This is a soft admission guard, not a hard memory limit; unusually large media
or other server processes can still raise memory pressure. Set
`MISSAV_MIN_FREE_RAM_MIB=0` to disable the guard, or adjust the profile using
the variables in `.env.example`. Existing environment overrides still apply.
