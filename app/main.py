import logging

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

from .config import load_settings
from .handlers import start, help_cmd, reset_cmd, document_handler, process_cmd


logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


async def on_startup(app) -> None:
    logger.info("Bot started")


def main() -> None:
    settings = load_settings()

    application = (
        ApplicationBuilder()
        .token(settings.bot_token)
        .build()
    )

    # Share settings via bot_data for handlers
    application.bot_data["settings"] = settings

    # Handlers
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CommandHandler("reset", reset_cmd))
    application.add_handler(CommandHandler("process", process_cmd))
    # UX aliases
    application.add_handler(CommandHandler("done", process_cmd))
    application.add_handler(CommandHandler("cancel", reset_cmd))

    application.add_handler(MessageHandler(filters.Document.ALL, document_handler))

    logger.info("Starting bot polling...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
