import os
from dataclasses import dataclass


@dataclass
class Settings:
    """Runtime configuration loaded from environment variables."""

    bot_token: str

    # UX / Telegram constraints
    max_files_per_batch: int = 10

    # Result mode: >= threshold -> Excel, else -> text
    min_excel_threshold: int = 51  # >= 51 -> Excel, < 51 -> text in chat

    # Safety limits (defensive defaults; can be tuned via env)
    # Max size of a single file we keep in RAM (bytes)
    max_single_file_bytes: int = 20_000_000

    # Max total bytes across all files in one user session (bytes)
    max_total_bytes_per_session: int = 60_000_000

    # ZIP hardening
    max_zip_entries: int = 200
    max_zip_uncompressed_bytes: int = 120_000_000


def _read_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Environment variable {name} must be integer, got: {raw!r}") from exc
    if value <= 0:
        raise RuntimeError(f"Environment variable {name} must be > 0, got: {value}")
    return value


def load_settings() -> Settings:
    """Load configuration from environment variables.

    Required:
      - BOT_TOKEN

    Optional:
      - MAX_FILES_PER_BATCH
      - MIN_EXCEL_THRESHOLD
      - MAX_SINGLE_FILE_BYTES
      - MAX_TOTAL_BYTES_PER_SESSION
      - MAX_ZIP_ENTRIES
      - MAX_ZIP_UNCOMPRESSED_BYTES
    """
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError(
            "BOT_TOKEN environment variable is required. "
            "Get it from BotFather and set BOT_TOKEN before running the bot."
        )

    return Settings(
        bot_token=token,
        max_files_per_batch=_read_int("MAX_FILES_PER_BATCH", 10),
        min_excel_threshold=_read_int("MIN_EXCEL_THRESHOLD", 51),
        max_single_file_bytes=_read_int("MAX_SINGLE_FILE_BYTES", 20_000_000),
        max_total_bytes_per_session=_read_int("MAX_TOTAL_BYTES_PER_SESSION", 60_000_000),
        max_zip_entries=_read_int("MAX_ZIP_ENTRIES", 200),
        max_zip_uncompressed_bytes=_read_int("MAX_ZIP_UNCOMPRESSED_BYTES", 120_000_000),
    )
