# Missav

A Python-only, modular multi-site media aggregation and Telegram bot project.

## Design principles

- Each website owns its scraping, search, listing, metadata, and download-extraction logic.
- Shared code is limited to reusable infrastructure: HTTP sessions, streaming downloads, models, queues, storage, and delivery.
- Site adapters return normalized internal models without sharing site-specific parsing logic.
- Add and test one site adapter at a time.

## Project status

The shared async HTTP layer and streaming download engine are in place. Neporn has its own search, video-page, and quality extraction adapter.

## Setup

Python 3.11 or newer is required.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
pytest
```

On Android/Termux, the same commands work after installing a supported Python version and build tools if required.

## Layout

```text
src/missav/
  config.py
  core/
    http.py             Shared async HTTP transport with streaming support
    downloader.py       Chunked streaming download engine and progress events
    models.py           Normalized result and quality models
    registry.py
    errors.py
  sites/
    base.py
    neporn/             Neporn-specific search, page parsing and quality extraction
tests/
  test_downloader.py
```

## Site adapter contract

A site adapter implements only the capabilities that the specific website supports. Search, listing, model/actor pages, categories, video metadata, and download extraction remain site-owned. The shared downloader accepts a normalized `VideoQuality`, preserving its signed URL and request headers.
