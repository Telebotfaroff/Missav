"""Application configuration loaded from environment variables."""

from dataclasses import dataclass
import os


def _csv_ints(value: str) -> tuple[int, ...]:
    values: list[int] = []
    for item in value.split(","):
        item = item.strip()
        if item:
            try:
                parsed = int(item)
            except ValueError as exc:
                raise ValueError(f"Expected comma-separated integer IDs, got {item!r}") from exc
            if parsed <= 0:
                raise ValueError("Telegram IDs must be positive integers")
            values.append(parsed)
    return tuple(dict.fromkeys(values))


@dataclass(frozen=True, slots=True)
class Settings:
    app_env: str = "development"
    log_level: str = "INFO"
    bot_token: str | None = None
    owner_ids: tuple[int, ...] = ()

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.getenv("BOT_TOKEN", "").strip() or None
        return cls(
            app_env=os.getenv("APP_ENV", "development").strip().lower(),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
            bot_token=token,
            owner_ids=_csv_ints(os.getenv("OWNER_IDS", "")),
        )
