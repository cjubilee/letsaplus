"""Start the bot with:  python main.py"""
import asyncio
import datetime
import logging

from dotenv import load_dotenv

load_dotenv()  # must run before the imports below, which read settings from .env

import os  # noqa: E402

from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters  # noqa: E402

import handlers  # noqa: E402
import db as store  # noqa: E402
import ai  # noqa: E402

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
# httpx logs full URLs at INFO level, and Telegram's URLs contain the bot token. Keep it out of the logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


async def nightly_backup(context):
    folder = os.getenv("BACKUP_DIR") or os.path.join(os.path.dirname(os.path.abspath(store.DB_PATH)), "backups")
    try:
        path = await asyncio.to_thread(store.backup, folder)
        logging.info("Backup saved: %s", path)
    except Exception:
        logging.exception("Backup failed")


def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN. Copy .env.example to .env and fill it in.")
    store.init_db()
    logging.info("AI services: %s", ", ".join(ai.providers()) or "none (offline practice mode)")
    app = Application.builder().token(token).post_init(handlers.set_commands).build()
    app.add_handler(CommandHandler("start", handlers.start))
    app.add_handler(CommandHandler("menu", handlers.home))
    app.add_handler(CommandHandler("help", handlers.help_screen))
    app.add_handler(CommandHandler("outline", handlers.outline_home))
    app.add_handler(CommandHandler("continue", handlers.continue_quiz))
    app.add_handler(CommandHandler("progress", handlers.progress_screen))
    app.add_handler(CommandHandler("stop", handlers.stop_quiz))
    app.add_handler(CommandHandler("deletemydata", handlers.delete_confirm))
    app.add_handler(CallbackQueryHandler(handlers.on_button))
    app.add_handler(MessageHandler(filters.Document.ALL, handlers.handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.handle_text))
    app.job_queue.run_daily(nightly_backup, time=datetime.time(3, 0, tzinfo=datetime.timezone.utc))
    app.run_polling()


if __name__ == "__main__":
    main()
