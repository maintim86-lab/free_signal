from __future__ import annotations

import asyncio
import csv
import io
import json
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
    MessageHandler,
    filters,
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
# Telegram username of the super admin (with or without @). Pressing the admin button signs in directly.
SUPER_ADMIN_USERNAME = os.getenv("SUPER_ADMIN_USER_NAME", "").strip().lstrip("@").lower()

MAX_FILE_BYTES = 1_000_000
POST_LABELS = {"blog": "Blog post", "update": "Update"}

TEMPLATE_CSV = (
    "kind,coin,direction,entry,sl,tp1,tp2,body\n"
    "free,BTC,long,90000,88000,93000,95000,Breakout above resistance\n"
    "premium,ETH,short,3200,3300,3050,2950,Rejection at supply zone\n"
)
TEMPLATE_JSON = json.dumps(
    {
        "signals": [
            {"kind": "free", "coin": "BTC", "direction": "long", "entry": 90000, "sl": 88000,
             "tp1": 93000, "tp2": 95000, "body": "Breakout above resistance"},
            {"kind": "premium", "content": "Any ready-made signal text goes here."},
        ]
    },
    indent=2,
)

FIELD_ALIASES = {
    "type": "kind", "message": "content", "text": "content", "symbol": "coin", "pair": "coin",
    "side": "direction", "stop_loss": "sl", "stoploss": "sl", "tp": "tp1", "take_profit": "tp1",
    "take_profit_1": "tp1", "take_profit_2": "tp2", "note": "body", "notes": "body",
}


# ---------------------------------------------------------------- database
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
        connection.execute(
            """CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL CHECK (kind IN ('blog', 'update')),
                title TEXT NOT NULL,
                body TEXT NOT NULL DEFAULT '',
                image_file_id TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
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


def add_post(kind: str, title: str, body: str, image_file_id: str | None = None,
             db_path: Path = DATABASE_PATH) -> int:
    if kind not in POST_LABELS:
        raise ValueError("Post kind must be 'blog' or 'update'.")
    with sqlite3.connect(db_path) as connection:
        cursor = connection.execute(
            "INSERT INTO posts (kind, title, body, image_file_id) VALUES (?, ?, ?, ?)",
            (kind, title.strip(), body.strip(), image_file_id),
        )
        return int(cursor.lastrowid)


def list_posts(kind: str | None = None, limit: int = 5, db_path: Path = DATABASE_PATH) -> list[dict]:
    query = "SELECT id, kind, title, body, image_file_id AS image FROM posts"
    params: list = []
    if kind:
        query += " WHERE kind = ?"
        params.append(kind)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(query, params).fetchall()]


def delete_post(post_id: int, db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM posts WHERE id = ?", (post_id,))


def get_setting(key: str, db_path: Path = DATABASE_PATH) -> str | None:
    with sqlite3.connect(db_path) as connection:
        row = connection.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(key: str, value: str, db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# ---------------------------------------------------------------- admin identity
def is_admin(user) -> bool:
    """True for ADMIN_USER_IDS and for the SUPER_ADMIN_USER_NAME account.

    The first time the super admin's username is seen, their numeric Telegram id is saved and
    used from then on, so someone who later takes over a released username cannot get in.
    """
    if user is None:
        return False
    if user.id in ADMIN_USER_IDS:
        return True
    if not SUPER_ADMIN_USERNAME:
        return False
    key = f"super_admin_id:{SUPER_ADMIN_USERNAME}"
    try:
        bound = get_setting(key)
        if bound is not None:
            return str(user.id) == bound
        if (getattr(user, "username", None) or "").lower() == SUPER_ADMIN_USERNAME:
            set_setting(key, str(user.id))
            return True
    except sqlite3.Error:
        logger.exception("Could not check admin status")
    return False


# ---------------------------------------------------------------- signal files (CSV / JSON)
def _normalise_row(raw: dict) -> dict:
    row = {}
    for key, value in raw.items():
        if key is None:
            continue
        name = str(key).strip().lower().replace(" ", "_")
        row[FIELD_ALIASES.get(name, name)] = "" if value is None else str(value).strip()
    return row


def parse_signal_file(filename: str, data: bytes) -> list[dict]:
    name = filename.lower()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("The file must be UTF-8 text.")
    if name.endswith(".json"):
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"Invalid JSON ({exc}).")
        if isinstance(payload, dict):
            payload = payload.get("signals", [payload])
        if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
            raise ValueError('JSON must be a list of signal objects, or {"signals": [...]}.')
        raw_rows = payload
    elif name.endswith(".csv"):
        raw_rows = list(csv.DictReader(io.StringIO(text)))
    else:
        raise ValueError("Send a .csv or .json file.")
    rows = [_normalise_row(item) for item in raw_rows]
    rows = [row for row in rows if any(row.values())]
    if not rows:
        raise ValueError("The file has no signal rows.")
    if len(rows) > 200:
        raise ValueError("Too many rows (the limit is 200).")
    return rows


def row_to_text(row: dict) -> str:
    content = row.get("content", "").strip()
    if content:
        return content
    head = row.get("title", "").strip() or " ".join(
        part for part in (row.get("coin", "").upper(), row.get("direction", "").upper()) if part
    )
    lines = [head] if head else []
    for label, key in (("Entry", "entry"), ("Stop loss", "sl"), ("TP1", "tp1"), ("TP2", "tp2")):
        if row.get(key, "").strip():
            lines.append(f"{label}: {row[key].strip()}")
    if row.get("body", "").strip():
        lines.append(row["body"].strip())
    return "\n".join(lines)


def build_signal_updates(rows: list[dict]) -> tuple[dict, list[str]]:
    """Return ({kind: (text, row_count)}, notes). Each kind in the file replaces that kind's signal."""
    blocks: dict[str, list[str]] = {"free": [], "premium": []}
    notes: list[str] = []
    for number, row in enumerate(rows, start=1):
        kind = (row.get("kind") or "free").lower()
        if kind not in blocks:
            notes.append(f"Row {number}: kind '{kind}' must be free or premium.")
            continue
        text = row_to_text(row)
        if not text:
            notes.append(f"Row {number}: nothing to publish.")
            continue
        blocks[kind].append(text)
    updates = {}
    for kind, items in blocks.items():
        if not items:
            continue
        combined = "\n\n".join(items)
        if len(combined) > 4000:
            notes.append(f"{kind}: {len(items)} rows come to {len(combined)} characters, over the 4000 limit. Split the file.")
            continue
        updates[kind] = (combined, len(items))
    return updates, notes


# ---------------------------------------------------------------- keyboards and posts
def home_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("Free signals", callback_data="free")],
        [InlineKeyboardButton("Premium signals", callback_data="premium")],
        [InlineKeyboardButton("BTC 1H signal", callback_data="btc")],
        [
            InlineKeyboardButton("Blog", callback_data="blog"),
            InlineKeyboardButton("Updates", callback_data="update"),
        ],
        [InlineKeyboardButton("✍️ Admin", callback_data="admin")],
    ]
    if DONATION_URL:
        buttons.append([InlineKeyboardButton("Donate", url=DONATION_URL)])
    return InlineKeyboardMarkup(buttons)


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("New blog post", callback_data="admin_blog"),
                InlineKeyboardButton("New update", callback_data="admin_update"),
            ],
            [InlineKeyboardButton("Upload signals file", callback_data="admin_upload")],
            [InlineKeyboardButton("Manage posts", callback_data="admin_posts")],
            [InlineKeyboardButton("Back to menu", callback_data="home")],
        ]
    )


ADMIN_PANEL_TEXT = (
    "✍️ Admin panel\n"
    "Pick an action. You can also send a .csv or .json signals file at any time."
)


async def send_post(bot, chat_id, post: dict) -> None:
    text = f"{post['title']}\n\n{post['body']}".strip()
    image = post.get("image")
    if not image:
        await bot.send_message(chat_id, text)
    elif len(text) <= 1024:
        await bot.send_photo(chat_id, image, caption=text)
    else:
        await bot.send_photo(chat_id, image, caption=post["title"][:1024])
        if post["body"]:
            await bot.send_message(chat_id, post["body"])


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


# ---------------------------------------------------------------- user commands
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
            "Use the buttons to view signals, the blog and updates.\n"
            "/btc shows the BTC 1-hour AI signal.\n"
            "Admins: tap ✍️ Admin or send /admin to upload signal files, "
            "publish blogs and updates, or use /publish_free and /publish_premium <message>."
        )


async def is_premium_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if user is None:
        return False
    if is_admin(user):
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


# ---------------------------------------------------------------- buttons
async def handle_admin_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user):
        await query.edit_message_text(
            "The admin area is only for the bot admin.", reply_markup=home_keyboard()
        )
        return
    data = query.data
    chat_id = query.message.chat_id if query.message else query.from_user.id

    if data == "admin":
        context.user_data.pop("awaiting", None)
        context.user_data.pop("pending_image", None)
        await query.edit_message_text(ADMIN_PANEL_TEXT, reply_markup=admin_keyboard())
    elif data in {"admin_blog", "admin_update"}:
        kind = data.removeprefix("admin_")
        context.user_data["awaiting"] = kind
        context.user_data.pop("pending_image", None)
        await query.edit_message_text(
            f"New {POST_LABELS[kind].lower()}.\n\n"
            "Send a photo with a caption, or plain text. The first line is the title, "
            "the rest is the text.\n"
            "For a long text with an image, send the photo first with no caption, "
            "then send the title and text.\n"
            "Send /cancel to stop."
        )
    elif data == "admin_upload":
        context.user_data["awaiting"] = "signals"
        await query.edit_message_text(
            "Send a .csv or .json file now.\n\n"
            "Columns: kind (free or premium), coin, direction, entry, sl, tp1, tp2, body. "
            "Or use a single content column for ready-made text.\n"
            "Each kind found in the file replaces the current signal of that kind. "
            "Kinds not in the file are left alone.\n"
            "Templates are below."
        )
        await context.bot.send_document(chat_id, TEMPLATE_CSV.encode(), filename="signals_template.csv")
        await context.bot.send_document(chat_id, TEMPLATE_JSON.encode(), filename="signals_template.json")
    elif data == "admin_posts" or data.startswith("del:"):
        if data.startswith("del:"):
            try:
                delete_post(int(data.split(":", 1)[1]))
            except (ValueError, sqlite3.Error):
                logger.exception("Could not delete post")
        posts = list_posts(limit=8)
        rows = [
            [InlineKeyboardButton(f"🗑 {POST_LABELS[p['kind']]}: {p['title'][:28]}", callback_data=f"del:{p['id']}")]
            for p in posts
        ]
        rows.append([InlineKeyboardButton("Back", callback_data="admin")])
        text = "Tap a post to delete it." if posts else "There are no posts yet."
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(rows))


async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()

    if query.data == "admin" or query.data.startswith(("admin_", "del:")):
        await handle_admin_button(update, context)
        return

    if query.data == "home":
        await query.edit_message_text(
            "Welcome to Free Signal. Choose an option below.", reply_markup=home_keyboard()
        )
        return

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

    if query.data in POST_LABELS:
        label = "blog posts" if query.data == "blog" else "updates"
        posts = list_posts(query.data, 5)
        if not posts:
            await query.edit_message_text(f"No {label} yet. Please check back later.", reply_markup=home_keyboard())
            return
        chat_id = query.message.chat_id if query.message else query.from_user.id
        await query.edit_message_text(f"Latest {label}:")
        for post in reversed(posts):
            await send_post(context.bot, chat_id, post)
        await context.bot.send_message(chat_id, "Menu", reply_markup=home_keyboard())
        return

    if query.data == "btc":
        await query.edit_message_text("Analysing BTC, one moment...")
        text = await asyncio.to_thread(_btc_signal_text)
        await query.edit_message_text(text, reply_markup=home_keyboard())
        return

    await query.edit_message_text("That option is not available.", reply_markup=home_keyboard())


# ---------------------------------------------------------------- admin commands and uploads
async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    if not is_admin(update.effective_user):
        await message.reply_text("This command is restricted to bot admins.")
        return
    context.user_data.pop("awaiting", None)
    await message.reply_text(ADMIN_PANEL_TEXT, reply_markup=admin_keyboard())


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_
