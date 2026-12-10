# Neporn + 1PORN Telegram Bot

Python-only Telegram search, page scanner, downloader and uploader using WZGram.

## Supported websites

- **Neporn** — search, video details, quality extraction and MP4 download.
- **1PORN** — search-form discovery, video listings, video details and MP4 quality extraction.

Each site has its own adapter. The bot does not register or query any other websites.

## Features

- Search both websites with one query.
- Send an individual video URL to load its available qualities.
- Send a model, studio/channel, category or listing URL to scan its video cards.
- Select an individual result or download all videos found on the scanned pages. Batch downloads let you choose a preferred quality, with automatic fallback per video.
- Parallel HTTP Range downloads with one aggregate progress callback; automatically falls back to sequential streaming when the origin does not advertise byte-range support.\n- Neporn defaults: 32 workers with 8 MiB ranges. 1PORN defaults: 32 workers with 2 MiB ranges.\n- Per-range retries, exact Content-Range/byte-count checks, atomic finalization and cleanup of incomplete files.\n- Download progress and Telegram upload through WZGram.
- One shared upload destination for both websites when `UPLOAD_CHAT_ID` is configured.
- Optional owner allow-list using `OWNER_IDS`.

Page scanning automatically follows up to 10 consecutive listing pages, deduplicates video URLs, and then offers individual videos or a batch download. If more pages remain after the limit, the bot reports that the next page can be scanned separately.

## Setup

Python 3.11+:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Set these required values in `.env`:

- `BOT_TOKEN` — token from BotFather.
- `API_ID` and `API_HASH` — Telegram API credentials from my.telegram.org.

Set `UPLOAD_CHAT_ID` to the shared destination channel ID or username. This is required for uploads so both websites always deliver to the same channel. Add the bot as an administrator in that channel with permission to post messages.

Optionally set `OWNER_IDS` to comma-separated Telegram user IDs to restrict bot usage. If blank, the bot is available to anyone who can message it.

Run:

```bash
python -m missav
```

## Main commands

- `/start` — bot home screen.
- `/help` — usage help.
- `/sites` — enabled sites.

Send a search phrase to search both sites. Send a supported Neporn or 1PORN URL to scan a page or load a video.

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

## Google Colab

Open [`notebooks/Run_Media_Bot_Colab.ipynb`](notebooks/Run_Media_Bot_Colab.ipynb) in Google Colab and run the cells from top to bottom. It clones the latest `main`, installs the bot, privately prompts for Telegram credentials and the shared upload channel, then starts the bot process. Keep the Colab runtime connected while using the bot; Colab is not an always-on host. The notebook does not save credentials into the notebook file.
