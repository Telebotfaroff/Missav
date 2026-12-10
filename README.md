# Missav

A Python-only, modular multi-site media aggregation and Telegram bot project.

## Design principles

- Each website owns its scraping, search, listing, metadata, and download-extraction logic.
- Shared code is limited to infrastructure that is genuinely reusable: HTTP sessions, retries, models, queues, storage, and delivery.
- Site adapters return normalized internal models without sharing site-specific parsing logic.
- Add and test one site adapter at a time.

## Project status

**Phase 1 — foundation in progress.** The repository currently contains the website audit tooling and research notes. The application foundation is being added before site adapters or Telegram handlers.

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
  config.py             Environment-backed settings
  core/
    http.py             Shared asynchronous HTTP transport
    models.py           Normalized result models
    registry.py         Site adapter registration and lookup
    errors.py           Shared application exceptions
  sites/
    base.py             Adapter contract only; no universal scraper
tests/
  test_registry.py
```

## Site adapter contract

A site adapter implements only the capabilities that the specific website supports. Search, listing, model/actor pages, categories, video metadata, and download extraction remain site-owned. The base class does not impose a common HTML structure or extraction strategy.

See [site research](docs/SITE_ADAPTER_RESEARCH.md) for the current audit notes.
