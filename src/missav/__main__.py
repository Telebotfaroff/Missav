"""Run the Telegram bot with: python -m missav."""

from __future__ import annotations

import logging
import os

from dotenv import load_dotenv

from missav.bot import MediaBot


def main() -> None:
    load_dotenv()
    # Colab/Jupyter may install root handlers before this module starts.
    # force=True ensures application startup logs are always visible in Cell 4.
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    logging.getLogger(__name__).info("MISSAV process starting; validating configuration...")
    token = os.getenv("BOT_TOKEN", "").strip()
    api_id = os.getenv("API_ID", "").strip()
    api_hash = os.getenv("API_HASH", "").strip()
    if not token or not api_id or not api_hash:
        raise SystemExit("Set BOT_TOKEN, API_ID and API_HASH in the environment.")
    owners = tuple(
        int(value.strip()) for value in os.getenv("OWNER_IDS", "").split(",")
        if value.strip()
    )
    upload_chat = os.getenv("UPLOAD_CHAT_ID", "").strip() or None
    if upload_chat and upload_chat.lstrip("-").isdigit():
        upload_chat = int(upload_chat)
    backup_chat = os.getenv("BACKUP_CHAT_ID", "").strip() or None
    if backup_chat and backup_chat.lstrip("-").isdigit():
        backup_chat = int(backup_chat)
    bot = MediaBot(
        bot_token=token,
        api_id=int(api_id),
        api_hash=api_hash,
        owner_ids=owners,
        upload_chat_id=upload_chat,
        backup_chat_id=backup_chat,
        download_dir=os.getenv("DOWNLOAD_DIR", "downloads"),
    )
    import asyncio
    asyncio.run(bot.run())


if __name__ == "__main__":
    main()
