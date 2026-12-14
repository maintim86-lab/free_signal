from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
)
logger = logging.getLogger(__name__)

DATABASE_PATH = Path(os.getenv("DATABASE_PATH", "free_signal.sqlite3"))
PREMIUM_CHAT_ID = os.getenv("PREMIUM_CHAT_ID", "").strip()
PREMIUM_URL = os.getenv("PREMIUM_URL", "").strip()
DONATION_URL = os.getenv("DONATION_URL", "").strip()
ADMIN_USER_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_USER_IDS", "").split(",")
    if value.strip()
}


def init_db(db_path: Path = DATABASE_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS signals (
                kind TEXT PRIMARY KEY CHECK (kind IN ('free', 'premium')),
                content TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )


def save_signal(kind: str, content: str, db_path: Path = DATABASE_PATH) -> None:
    if kind not in {"free", "premium"}:
        raise ValueError("Signal kind must be 'free' or 'premium'.")
    if not content.strip():
        raise ValueError("Signal content cannot be empty.")
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """INSERT INTO signals (kind, content, updated_at)
               VALUES (?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(kind) DO UPDATE SET
                   content = excluded.content,
                   updated_at = excluded.updated_at""",
            (kind, content.strip()),
        )


def get_signal(kind: str, db_path: Path = DATABASE_PATH) -> str | None:
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT content FROM signals WHERE kind = ?", (kind,)
        ).fetchone()
    return row[0] if row else None


def home_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("Free signals", callback_data="free")],
        [InlineKeyboardButton("Premium signals", callback_data="premium")],
        [InlineKeyboardButton("BTC 1H signal", callback_data="btc")],
    ]
    if DONATION_URL:
        buttons.append([InlineKeyboardButton("Donate", url=DONATION_URL)])
    return InlineKeyboardMarkup(buttons)


def _btc_signal_text() -> str:
    # Imported here so the free/premium bot still runs if the ML packages are not installed.
    try:
        from btc_agent import get_btc_1h_signal
    except ImportError:
        logger.exception("btc_agent dependencies are missing")
        return "The BTC agent is not available yet: install the packages in requirements.txt."
    try:
        return get_btc_1h_signal()
    except Exception:
        logger.exception("BTC signal failed")
        return "The BTC signal could not be generated right now. Please try again later."


async def btc_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    waiting = await message.reply_text("Analysing BTC, one moment...")
    text = await asyncio.to_thread(_btc_signal_text)
    await waiting.edit_text(text, reply_markup=home_keyboard())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(
            "Welcome to Free Signal. Choose an option below.",
            reply_markup=home_keyboard(),
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(
            "Use the buttons to view the latest signals or donation link.\n"
            "/btc shows the BTC 1-hour AI signal.\n"
            "Admins can publish with /publish_free <message> or "
            "/publish_premium <message>."
        )


async def is_premium_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if user is None:
        return False
    if user.id in ADMIN_USER_IDS:
        return True
    if not PREMIUM_CHAT_ID:
        return False
    try:
        member = await context.bot.get_chat_member(PREMIUM_CHAT_ID, user.id)
    except TelegramError:
        logger.exception("Could not verify premium membership for user %s", user.id)
        return False
    return member.status in {"member", "administrator", "creator"} or bool(
        getattr(member, "is_member", False)
    )


async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()

    if query.data == "free":
        content = get_signal("free")
        text = content or "No free signal has been published yet. Please check back later."
        await query.edit_message_text(text, reply_markup=home_keyboard())
        return

    if query.data == "premium":
        if not await is_premium_member(update, context):
            text = "Premium signals are for members of our premium channel."
            keyboard = (
                InlineKeyboardMarkup([[InlineKeyboardButton("View premium access", url=PREMIUM_URL)]])
                if PREMIUM_URL
                else home_keyboard()
            )
            await query.edit_message_text(text, reply_markup=keyboard)
            return
        content = get_signal("premium")
        text = content or "No premium signal has been published yet. Please check back later."
        await query.edit_message_text(text, reply_markup=home_keyboard())
        return

    if query.data == "btc":
        await query.edit_message_text("Analysing BTC, one moment...")
        text = await asyncio.to_thread(_btc_signal_text)
        await query.edit_message_text(text, reply_markup=home_keyboard())
        return

    await query.edit_message_text("That option is not available.", reply_markup=home_keyboard())


async def publish_signal(
    update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str
) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    if user.id not in ADMIN_USER_IDS:
        await message.reply_text("This command is restricted to bot admins.")
        return

    command_text = message.text or ""
    _, _, content = command_text.partition(" ")
    content = content.strip()
    if not content:
        await message.reply_text(f"Usage: /publish_{kind} <signal text>")
        return
    if len(content) > 4000:
        await message.reply_text("Signal text must be 4000 characters or fewer.")
        return

    try:
        save_signal(kind, content)
    except (OSError, sqlite3.Error):
        logger.exception("Failed to save %s signal", kind)
        await message.reply_text("The signal could not be saved. Check the bot logs.")
        return
    await message.reply_text(f"Latest {kind} signal saved.")


async def publish_free(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await publish_signal(update, context, "free")


async def publish_premium(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await publish_signal(update, context, "premium")


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN before starting the bot.")
    init_db()
    application = Application.builder().token(token).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("btc", btc_command))
    application.add_handler(CommandHandler("publish_free", publish_free))
    application.add_handler(CommandHandler("publish_premium", publish_premium))
    application.add_handler(CallbackQueryHandler(handle_button))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
