from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import agent_store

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
BOT_VERSION = "2026-12-26"


def _parse_admins(raw: str) -> tuple[set[str], set[int]]:
    """SUPER_ADMIN_USER_NAME can hold usernames and/or numeric Telegram ids, comma separated."""
    usernames: set[str] = set()
    ids: set[int] = set()
    for token in raw.split(","):
        token = token.strip().strip("\"'").strip().lstrip("@").strip().lower()
        if not token:
            continue
        if token.isdigit():
            ids.add(int(token))
        else:
            usernames.add(token)
    return usernames, ids


SUPER_ADMIN_USERNAMES, SUPER_ADMIN_IDS = _parse_admins(
    os.getenv("SUPER_ADMIN_USER_NAME") or os.getenv("SUPER_ADMIN_USERNAME") or ""
)

MAX_FILE_BYTES = 1_000_000
AGENT_SYMBOLS = [s.strip().upper() for s in os.getenv("AGENT_SYMBOLS", "BTC,ETH,SOL,BNB,XRP").split(",") if s.strip()]
AGENT_SCAN_MINUTES = max(5, int(os.getenv("AGENT_SCAN_MINUTES", "15")))
AGENT_AUTOSCAN = os.getenv("AGENT_AUTOSCAN", "1") != "0"
AGENT_CHAT_ID = os.getenv("AGENT_CHAT_ID", "").strip()
_agent_lock: asyncio.Lock | None = None
WEB_ORIGINS = tuple(o.strip().rstrip("/") for o in os.getenv("SITE_ORIGIN", "*").split(",") if o.strip()) or ("*",)
WEB_RUNS_PER_IP = int(os.getenv("WEB_RUNS_PER_IP_HOUR", "5"))
WEB_RUNS_PER_HOUR = int(os.getenv("WEB_RUNS_PER_HOUR", "20"))
WEB_CACHE_SECONDS = int(os.getenv("WEB_CACHE_MINUTES", "15")) * 60
BROADCAST_WEAK = os.getenv("BROADCAST_WEAK", "") == "1"
WEB_LOOP: asyncio.AbstractEventLoop | None = None
WEB_BOT = None
_web_runs: dict[str, list[float]] = {}
_web_lock = threading.Lock()
_run_lock = threading.Lock()


class AgentBusy(RuntimeError):
    pass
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
    "tf": "timeframe", "interval": "timeframe", "probability": "confidence", "prob": "confidence",
    "last_price": "price", "close": "price", "action": "suggestion", "signal": "suggestion",
}

AI_TEMPLATE_CSV = (
    "coin,timeframe,direction,price,confidence,suggestion,entry,sl,tp1,tp2,body\n"
    "BTC,1H,up,97000,62.5,LONG,97000,95500,98500,100000,Momentum building above the 12 EMA\n"
    "ETH,1H,down,3200,58,SHORT,3200,3300,3050,2950,Weak bounce into resistance\n"
)
AI_TEMPLATE_JSON = json.dumps(
    {
        "signals": [
            {"coin": "BTC", "timeframe": "1H", "direction": "up", "price": 97000, "confidence": 62.5,
             "suggestion": "LONG", "entry": 97000, "sl": 95500, "tp1": 98500, "tp2": 100000},
            {"coin": "SOL", "content": "Any ready-made signal text goes here."},
        ]
    },
    indent=2,
)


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
        connection.execute(
            """CREATE TABLE IF NOT EXISTS ai_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL,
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


def get_post(post_id: int, db_path: Path = DATABASE_PATH) -> dict | None:
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT id, kind, title, body, image_file_id AS image FROM posts WHERE id = ?", (post_id,)
        ).fetchone()
    return dict(row) if row else None


def update_post_text(post_id: int, title: str, body: str, db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE posts SET title = ?, body = ? WHERE id = ?", (title.strip(), body.strip(), post_id))


def set_post_image(post_id: int, file_id: str | None, db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE posts SET image_file_id = ? WHERE id = ?", (file_id, post_id))


def replace_ai_signals(items: list[tuple[str, str]], db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM ai_signals")
        connection.executemany("INSERT INTO ai_signals (label, content) VALUES (?, ?)", items)


def clear_ai_signals(db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM ai_signals")


def get_ai_signals_text(db_path: Path = DATABASE_PATH) -> str | None:
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute("SELECT content, updated_at FROM ai_signals ORDER BY id").fetchall()
    if not rows:
        return None
    updated = max(row[1] for row in rows)[:16]
    return (
        "\n\n".join(row[0] for row in rows)
        + f"\n\nUpdated: {updated} UTC\nNote: informational analysis, not financial advice."
    )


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
def admin_status(user) -> tuple[bool, str]:
    """Return (is_admin, explanation). The explanation is only ever shown to the user themselves."""
    if user is None:
        return False, "No Telegram user on this update."
    if user.id in ADMIN_USER_IDS or user.id in SUPER_ADMIN_IDS:
        return True, "Your Telegram id is on the admin list."
    if not (SUPER_ADMIN_USERNAMES or SUPER_ADMIN_IDS or ADMIN_USER_IDS):
        return False, (
            "No admin is set up on this bot. Add SUPER_ADMIN_USER_NAME to the variables of the service "
            "running bot.py, then redeploy."
        )
    username = (getattr(user, "username", None) or "").lower()
    try:
        for name in SUPER_ADMIN_USERNAMES:
            key = f"super_admin_id:{name}"
            bound = get_setting(key)
            if bound is not None and str(user.id) == bound:
                return True, "Signed in by username."
            if username == name:
                if bound is None:
                    # First sign-in: remember the numeric id so a later owner of the same username cannot get in.
                    set_setting(key, str(user.id))
                    return True, "Signed in by username."
                return False, (
                    "Your username is already linked to a different Telegram account. "
                    f"To override, add {user.id} to ADMIN_USER_IDS and redeploy."
                )
    except sqlite3.Error:
        logger.exception("Could not check admin status")
        return False, "The bot database could not be read. Check the bot logs."
    if not username:
        return False, (
            "Your Telegram account has no username. Set one in Telegram Settings, "
            f"or add your id {user.id} to ADMIN_USER_IDS (or SUPER_ADMIN_USER_NAME) and redeploy."
        )
    return False, f"Your username @{username} does not match SUPER_ADMIN_USER_NAME."


def is_admin(user) -> bool:
    return admin_status(user)[0]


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


def _arrow(value: str) -> str:
    v = value.strip().lower()
    if v in {"up", "long", "buy", "bull", "bullish"}:
        return "UP [^]"
    if v in {"down", "short", "sell", "bear", "bearish"}:
        return "DOWN [v]"
    return value.upper()


def _money(value: str) -> str:
    try:
        number = float(value.replace(",", "").lstrip("$"))
    except ValueError:
        return value
    return f"${number:,.2f}" if abs(number) >= 1 else f"${number:.6g}"


def _percent(value: str) -> str:
    try:
        return f"{float(value.replace('%', '')):.1f}%"
    except ValueError:
        return value


def ai_row_to_text(row: dict) -> str:
    coin = (row.get("coin") or "BTC").upper()
    timeframe = (row.get("timeframe") or "1H").upper()
    lines = [f"{coin} {timeframe} TOP TRADER SIGNAL"]
    if row.get("content", "").strip():
        lines.append(row["content"].strip())
    fields = (
        ("Price", "price", _money), ("Prediction", "direction", _arrow), ("Confidence", "confidence", _percent),
        ("Suggestion", "suggestion", str.upper), ("Entry", "entry", _money), ("Stop loss", "sl", _money),
        ("TP1", "tp1", _money), ("TP2", "tp2", _money),
    )
    for label, key, fmt in fields:
        value = row.get(key, "").strip()
        if value:
            lines.append(f"{label:<11}: {fmt(value)}")
    if row.get("body", "").strip():
        lines.append(row["body"].strip())
    return "\n".join(lines) if len(lines) > 1 else ""


def build_ai_updates(rows: list[dict]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return ([(label, text)], notes). An AI file replaces all previously uploaded AI signals."""
    items: list[tuple[str, str]] = []
    notes: list[str] = []
    for number, row in enumerate(rows, start=1):
        text = ai_row_to_text(row)
        if not text:
            notes.append(f"Row {number}: nothing to publish.")
            continue
        items.append((text.splitlines()[0], text))
    if sum(len(text) + 2 for _, text in items) > 3800:
        return [], notes + ["The signals come to more than 3800 characters. Split the file."]
    return items, notes


# ---------------------------------------------------------------- keyboards and posts
def home_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("Free signals", callback_data="free")],
        [InlineKeyboardButton("Premium signals", callback_data="premium")],
        [InlineKeyboardButton("BTC 1H Top Trader Signal", callback_data="btc")],
        [InlineKeyboardButton("Top Trader Signals", callback_data="agent")],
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
            [InlineKeyboardButton("📈 Get Top Trader Signals", callback_data="admin_agent")],
            [
                InlineKeyboardButton("New blog post", callback_data="admin_blog"),
                InlineKeyboardButton("New update", callback_data="admin_update"),
            ],
            [InlineKeyboardButton("Upload free/premium signals", callback_data="admin_upload")],
            [InlineKeyboardButton("Upload top trader signals", callback_data="admin_ai")],
            [
                InlineKeyboardButton("Edit/delete posts", callback_data="admin_posts"),
                InlineKeyboardButton("Clear uploaded signals", callback_data="admin_ai_clear"),
            ],
            [InlineKeyboardButton("Back to menu", callback_data="home")],
        ]
    )


def _posts_menu() -> tuple[str, InlineKeyboardMarkup]:
    posts = list_posts(limit=8)
    rows = [
        [InlineKeyboardButton(f"{POST_LABELS[p['kind']]}: {p['title'][:30]}", callback_data=f"post:{p['id']}")]
        for p in posts
    ]
    rows.append([InlineKeyboardButton("Back", callback_data="admin")])
    text = "Tap a post to edit or delete it." if posts else "There are no posts yet."
    return text, InlineKeyboardMarkup(rows)


def _post_menu(post: dict) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"{POST_LABELS[post['kind']]} #{post['id']}\n\n{post['title']}\n\n{post['body'][:600]}\n\n"
        f"Image: {'yes' if post['image'] else 'no'}"
    )
    rows = [[
        InlineKeyboardButton("Edit text", callback_data=f"edit:{post['id']}"),
        InlineKeyboardButton("Replace image" if post["image"] else "Add image", callback_data=f"img:{post['id']}"),
    ]]
    if post["image"]:
        rows.append([InlineKeyboardButton("Remove image", callback_data=f"noimg:{post['id']}")])
    rows.append([InlineKeyboardButton("🗑 Delete", callback_data=f"del:{post['id']}")])
    rows.append([InlineKeyboardButton("Back to list", callback_data="admin_posts")])
    return text, InlineKeyboardMarkup(rows)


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
    try:
        uploaded = get_ai_signals_text()
    except sqlite3.Error:
        logger.exception("Could not read uploaded AI signals")
        uploaded = None
    if uploaded:
        return uploaded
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
    waiting = await message.reply_text("Loading top trader signals, one moment...")
    text = await asyncio.to_thread(_btc_signal_text)
    await waiting.edit_text(text, reply_markup=home_keyboard())


def _remember_chat(update: Update, resubscribe: bool = False) -> None:
    """Private chats that talk to the bot receive the signals that website visitors generate."""
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        return
    try:
        agent_store.add_subscriber(chat.id, resubscribe=resubscribe)
    except sqlite3.Error:
        logger.exception("Could not save subscriber")


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is None or update.effective_message is None:
        return
    await asyncio.to_thread(agent_store.set_active, chat.id, False)
    await update.effective_message.reply_text("You will no longer get signal messages. Send /start to turn them back on.")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _remember_chat(update, resubscribe=True)
    if update.message:
        await update.message.reply_text(
            "Welcome to Free Signal. Choose an option below.",
            reply_markup=home_keyboard(),
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(
            "Use the buttons to view signals, the blog and updates.\n"
            "/btc (or the BTC button) shows the BTC top trader signal.\n"
            "/agent shows the latest Top Trader Signals; admins can use ✍️ Admin → Get Top Trader Signals (or /analyze SOL).\n"
            "/stop turns off signal messages, /start turns them back on.\n"
            "/whoami shows your Telegram id and admin status.\n"
            "Admins: tap ✍️ Admin or send /admin to upload signal and top trader signal files, "
            "add or edit blogs and updates with images, or use /publish_free and /publish_premium <message>."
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
            "The admin area is only for the bot admin. Send /whoami to see why.", reply_markup=home_keyboard()
        )
        return
    data = query.data
    state = context.user_data
    chat_id = query.message.chat_id if query.message else query.from_user.id

    if data == "admin":
        state.pop("awaiting", None)
        state.pop("pending_image", None)
        await query.edit_message_text(ADMIN_PANEL_TEXT, reply_markup=admin_keyboard())
    elif data in {"admin_blog", "admin_update"}:
        kind = data.removeprefix("admin_")
        state["awaiting"] = kind
        state.pop("pending_image", None)
        await query.edit_message_text(
            f"New {POST_LABELS[kind].lower()}.\n\n"
            "Send a photo with a caption, or plain text. The first line is the title, "
            "the rest is the text.\n"
            "For a long text with an image, send the photo first with no caption, "
            "then send the title and text.\n"
            "Send /cancel to stop."
        )
    elif data == "admin_upload":
        state["awaiting"] = "signals"
        await query.edit_message_text(
            "Send a .csv or .json file now for the free and premium signals.\n\n"
            "Columns: kind (free or premium), coin, direction, entry, sl, tp1, tp2, body. "
            "Or use a single content column for ready-made text.\n"
            "Each kind found in the file replaces the current signal of that kind. "
            "Kinds not in the file are left alone. Templates are below."
        )
        await context.bot.send_document(chat_id, TEMPLATE_CSV.encode(), filename="signals_template.csv")
        await context.bot.send_document(chat_id, TEMPLATE_JSON.encode(), filename="signals_template.json")
    elif data == "admin_ai":
        state["awaiting"] = "ai"
        await query.edit_message_text(
            "Send a .csv or .json file now for the top trader signals.\n\n"
            "Columns: coin, timeframe, direction (up/down), price, confidence, suggestion "
            "(LONG/SHORT/NEUTRAL), entry, sl, tp1, tp2, body. Or use a content column for ready-made text.\n"
            "The file replaces the uploaded top trader signals shown to users, and the BTC signal button uses it "
            "instead of the live agent until you clear it. Templates are below."
        )
        await context.bot.send_document(chat_id, AI_TEMPLATE_CSV.encode(), filename="ai_signals_template.csv")
        await context.bot.send_document(chat_id, AI_TEMPLATE_JSON.encode(), filename="ai_signals_template.json")
    elif data == "admin_ai_clear":
        clear_ai_signals()
        await query.edit_message_text(
            "Uploaded signals cleared. The BTC signal button is live again.",
            reply_markup=admin_keyboard(),
        )
    elif data == "admin_agent":
        state["awaiting"] = "agent"
        await query.edit_message_text(
            "Get top trader signals.\n\nSend a pair, for example BTC, SOL or ETHUSDT. I will show the progress, "
            "then the signal, and ask whether to post it to the dashboard.\n/cancel to stop."
        )
    elif data.startswith(("apd:", "apa:", "apx:")):
        action, _, token = data.partition(":")
        pending = _pending_signals.pop(token, None)
        if pending is None:
            await query.edit_message_text(
                "That signal is no longer available (already posted, discarded or expired).", reply_markup=_after_agent_keyboard()
            )
        elif action == "apx":
            await query.edit_message_text("Discarded. Nothing was posted.", reply_markup=_after_agent_keyboard())
        else:
            await query.edit_message_text("Posting...")
            try:
                row = await asyncio.to_thread(agent_store.save_signal, pending["signal"])
                mirrored = await asyncio.to_thread(agent_store.mirror_to_github, [agent_store.to_post(row)])
            except Exception:
                logger.exception("Could not post the agent signal")
                await query.edit_message_text("The signal could not be saved. Check the bot logs.", reply_markup=_after_agent_keyboard())
                return
            lines = ["Posted to the dashboard." if mirrored else
                     "Saved in the bot, but the website file could not be updated. Check GITHUB_TOKEN and GITHUB_REPO in the bot's variables."]
            if action == "apa":
                sent = await broadcast_signal(context.bot, agent_store.format_text(row))
                lines.append(f"Sent to {sent} bot user{'' if sent == 1 else 's'}.")
            await query.edit_message_text("\n".join(lines), reply_markup=_after_agent_keyboard())
    elif data == "admin_posts" or data.startswith("del:"):
        if data.startswith("del:"):
            try:
                delete_post(int(data.split(":", 1)[1]))
            except (ValueError, sqlite3.Error):
                logger.exception("Could not delete post")
        state.pop("awaiting", None)
        text, markup = _posts_menu()
        await query.edit_message_text(text, reply_markup=markup)
    else:  # post:<id>, edit:<id>, img:<id>, noimg:<id>
        action, _, raw = data.partition(":")
        post = get_post(int(raw)) if raw.isdigit() else None
        if post is None:
            text, markup = _posts_menu()
            await query.edit_message_text("That post no longer exists.\n\n" + text, reply_markup=markup)
        elif action == "post":
            state.pop("awaiting", None)
            text, markup = _post_menu(post)
            await query.edit_message_text(text, reply_markup=markup)
        elif action == "edit":
            state["awaiting"] = f"edit:{post['id']}"
            await query.edit_message_text(
                "Send the new title on the first line and the text below it. "
                "The image stays as it is. /cancel to stop."
            )
        elif action == "img":
            state["awaiting"] = f"img:{post['id']}"
            await query.edit_message_text("Send the new photo. /cancel to stop.")
        elif action == "noimg":
            set_post_image(post["id"], None)
            text, markup = _post_menu(get_post(post["id"]))
            await query.edit_message_text(text, reply_markup=markup)


async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    _remember_chat(update)

    if query.data == "admin" or query.data.startswith(("admin_", "del:", "post:", "edit:", "img:", "noimg:", "apd:", "apa:", "apx:")):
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

    if query.data == "agent":
        rows = await asyncio.to_thread(agent_store.recent_signals, 5)
        text = agent_store.format_list(rows) if rows else "The agent has not generated a signal yet. Please check back soon."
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
        await query.edit_message_text("Loading top trader signals, one moment...")
        text = await asyncio.to_thread(_btc_signal_text)
        await query.edit_message_text(text, reply_markup=home_keyboard())
        return

    await query.edit_message_text("That button is from an older menu. Send /start to refresh.", reply_markup=home_keyboard())


# ---------------------------------------------------------------- admin commands and uploads
async def whoami_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    ok, reason = admin_status(user)
    await message.reply_text(
        f"Your Telegram id: {user.id}\n"
        f"Your username: {'@' + user.username if user.username else '(none)'}\n"
        f"Admin: {'yes' if ok else 'no'}\n{reason}\n"
        f"Bot version: {BOT_VERSION}"
    )


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    if not is_admin(update.effective_user):
        await message.reply_text("This command is restricted to bot admins. Send /whoami to see why.")
        return
    context.user_data.pop("awaiting", None)
    await message.reply_text(ADMIN_PANEL_TEXT, reply_markup=admin_keyboard())


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("awaiting", None)
    context.user_data.pop("pending_image", None)
    if update.effective_message:
        await update.effective_message.reply_text("Cancelled.", reply_markup=home_keyboard())


async def admin_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Text or photo from the admin while writing a post, editing a post, or replacing an image."""
    message = update.effective_message
    if message is None or not is_admin(update.effective_user):
        return
    awaiting = context.user_data.get("awaiting")
    if awaiting is None:
        await message.reply_text("Tap ✍️ Admin or send /admin to choose an action.")
        return
    text = (message.caption or message.text or "").strip()

    if awaiting == "agent":
        if not text:
            await message.reply_text("Send a symbol like BTC, SOL or ETHUSDT, or /cancel.")
            return
        await start_agent_run(message, context, text)
        return

    if awaiting.startswith("img:"):
        if not message.photo:
            await message.reply_text("Please send a photo, or /cancel.")
            return
        set_post_image(int(awaiting[4:]), message.photo[-1].file_id)
        context.user_data.pop("awaiting", None)
        await message.reply_text("Image saved.", reply_markup=admin_keyboard())
        return

    editing = awaiting.startswith("edit:")
    if awaiting not in POST_LABELS and not editing:
        await message.reply_text("Send a .csv or .json file, or /cancel.")
        return

    pending = None if editing else context.user_data.pop("pending_image", None)
    image = message.photo[-1].file_id if message.photo else pending
    if message.photo and not text:
        if editing:
            await message.reply_text("Send the new title and text. To change the image, tap Replace image.")
            return
        context.user_data["pending_image"] = image
        await message.reply_text("Image received. Now send the title on the first line and the text below it.")
        return

    title, _, body = text.partition("\n")
    title, body = title.strip(), body.strip()
    if not title or len(title) > 200 or len(body) > 4000:
        if pending and not message.photo:
            context.user_data["pending_image"] = pending
        await message.reply_text("Start with a title (up to 200 characters); the text can be up to 4000.")
        return
    try:
        if editing:
            post_id = int(awaiting[5:])
            update_post_text(post_id, title, body)
            if message.photo:
                set_post_image(post_id, image)
        else:
            add_post(awaiting, title, body, image)
    except (OSError, sqlite3.Error):
        logger.exception("Failed to save post")
        await message.reply_text("The post could not be saved. Check the bot logs.")
        return
    context.user_data.pop("awaiting", None)
    done = "Post updated." if editing else f"{POST_LABELS[awaiting]} published{' with image' if image else ''}."
    await message.reply_text(done, reply_markup=admin_keyboard())


async def admin_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A .csv or .json file from the admin: AI signals if "Upload top trader signals" was tapped, else free/premium."""
    message = update.effective_message
    if message is None or message.document is None or not is_admin(update.effective_user):
        return
    document = message.document
    name = document.file_name or ""
    if not name.lower().endswith((".csv", ".json")):
        await message.reply_text("Send a .csv or .json signals file.")
        return
    if (document.file_size or 0) > MAX_FILE_BYTES:
        await message.reply_text("That file is too large (the limit is 1 MB).")
        return
    ai_mode = context.user_data.get("awaiting") == "ai"
    try:
        telegram_file = await document.get_file()
        data = bytes(await telegram_file.download_as_bytearray())
        rows = parse_signal_file(name, data)
        if ai_mode:
            items, notes = build_ai_updates(rows)
            if items:
                replace_ai_signals(items)
            lines = (
                [f"Top trader signals updated from {len(items)} row(s). The BTC signal button and /btc now show them."]
                if items else ["No signals were updated."]
            )
        else:
            updates, notes = build_signal_updates(rows)
            for kind, (content, _) in updates.items():
                save_signal(kind, content)
            lines = [f"Updated the {kind} signal from {count} row(s)." for kind, (_, count) in updates.items()]
            if not updates:
                lines.append("No signals were updated.")
    except ValueError as exc:
        await message.reply_text(f"Could not read the file: {exc}")
        return
    except (TelegramError, OSError, sqlite3.Error):
        logger.exception("Signal file import failed")
        await message.reply_text("The file could not be processed. Check the bot logs.")
        return

    context.user_data.pop("awaiting", None)
    await message.reply_text("\n".join(lines + notes), reply_markup=admin_keyboard())


def _agent_lock_for_loop() -> asyncio.Lock:
    global _agent_lock
    if _agent_lock is None:
        _agent_lock = asyncio.Lock()
    return _agent_lock


def _run_agent(symbol: str, timeout: float | None = None, progress=None) -> dict:
    # Imported here so the bot still runs if the machine-learning packages are not installed.
    try:
        from signal_agent import generate_signal
    except ImportError as exc:
        raise RuntimeError("The signal service needs the packages in requirements.txt.") from exc
    if not _run_lock.acquire(timeout=-1 if timeout is None else timeout):  # one agent run at a time
        raise AgentBusy("Busy with another request. Try again in a minute.")
    try:
        return generate_signal(symbol, progress=progress)
    finally:
        _run_lock.release()


def _save_and_mirror(signals: list[dict]) -> list[dict]:
    rows = [agent_store.save_signal(sig) for sig in signals]
    agent_store.mirror_to_github([agent_store.to_post(row) for row in rows])
    return rows


async def broadcast_signal(bot, text: str) -> int:
    """Send a signal message to every active bot user. Blocked users are switched off."""
    sent = 0
    for chat_id in await asyncio.to_thread(agent_store.active_subscribers):
        for attempt in range(2):
            try:
                await bot.send_message(chat_id, text)
                sent += 1
                break
            except Forbidden:  # the user blocked the bot
                await asyncio.to_thread(agent_store.set_active, chat_id, False)
                break
            except RetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
            except TelegramError:
                logger.exception("Could not message %s", chat_id)
                break
        await asyncio.sleep(0.05)  # stay under Telegram's ~30 messages per second
    logger.info("Signal sent to %d bot users", sent)
    return sent


def _schedule_broadcast(text: str) -> bool:
    if WEB_LOOP is None or WEB_BOT is None:
        return False

    async def job() -> None:
        try:
            await broadcast_signal(WEB_BOT, text)
        except Exception:
            logger.exception("Broadcast failed")

    asyncio.run_coroutine_threadsafe(job(), WEB_LOOP)
    return True


def _allow_web_run(ip: str, now: float) -> bool:
    with _web_lock:
        window = now - 3600
        mine = [t for t in _web_runs.get(ip, []) if t > window]
        everyone = sum(1 for times in _web_runs.values() for t in times if t > window)
        allowed = len(mine) < WEB_RUNS_PER_IP and everyone < WEB_RUNS_PER_HOUR
        if allowed:
            mine.append(now)
        _web_runs[ip] = mine
        return allowed


# ---- website requests: generate (with progress) -> the visitor confirms -> publish
WEB_JOB_TTL = 30 * 60
WEB_MAX_QUEUE = 3
DAILY_LIMIT = int(os.getenv("DAILY_SIGNAL_LIMIT", "3"))  # signal requests per visitor per 24 hours; admins are unlimited
DAILY_LIMIT_IP = int(os.getenv("DAILY_SIGNAL_LIMIT_IP", "15"))  # looser cap per network address
_CLIENT_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
VOTE_LIMIT_PER_IP = int(os.getenv("VOTES_PER_IP_HOUR", "120"))
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_web_cache: dict[str, tuple[float, dict]] = {}  # symbol -> (time, signal) generated but not necessarily posted
_vote_runs: dict[str, list[float]] = {}
_VOTE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_VOTER_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


_admin_cache: dict[str, tuple[float, bool, str]] = {}  # sha256(token) -> (expires, is_admin, reason); the token itself is never kept
_verify_runs: dict[str, list[float]] = {}


def _allow_verify(ip: str, now: float) -> bool:
    with _web_lock:
        recent = [t for t in _verify_runs.get(ip, []) if t > now - 3600]
        allowed = len(recent) < 30
        if allowed:
            recent.append(now)
        _verify_runs[ip] = recent
        return allowed


def web_check_admin(auth_header: str, ip: str) -> tuple[bool, str | None]:
    """The webapp's admin panel sends the admin's GitHub token. It counts as admin when that token can
    write to GITHUB_REPO, the same repo the signals are published to. Returns (is_admin, error)."""
    parts = str(auth_header or "").split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return False, None  # an ordinary visitor
    token = parts[1].strip()
    if not agent_store.GITHUB_REPO:
        return False, "The bot has no GITHUB_REPO set, so it cannot verify admins."
    key = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    with _web_lock:
        hit = _admin_cache.get(key)
    if hit and hit[0] > now:
        return hit[1], (None if hit[1] else hit[2])
    if not _allow_verify(ip, now):
        return False, "Too many admin checks. Try again later."
    ok, reason, ttl = False, "Could not reach GitHub to check the token.", 0
    try:
        import requests

        response = requests.get(
            f"https://api.github.com/repos/{agent_store.GITHUB_REPO}", timeout=10,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        repo, code = agent_store.GITHUB_REPO, response.status_code
        if code == 200:
            ok = bool((response.json().get("permissions") or {}).get("push"))
            reason, ttl = ("", 600) if ok else (f"The token's account can see '{repo}' but cannot write to it (HTTP 200, no push permission).", 20)
        elif code == 401:
            reason, ttl = "GitHub says this token is invalid or expired (HTTP 401). Create a new token and set it up again in this panel.", 20
        elif code == 404:
            reason, ttl = (f"GitHub cannot find the repository '{repo}' with this token (HTTP 404). The bot's GITHUB_REPO must be exactly "
                           "owner/repo, and the token must have access to that repository."), 20
        elif code == 403:
            reason, ttl = f"GitHub refused the request for '{repo}' (HTTP 403): the token lacks permission, or GitHub is rate limiting.", 20
        else:
            reason = f"GitHub answered HTTP {code} when checking '{repo}'."
    except Exception:
        logger.exception("Admin check failed")
    if ttl:
        with _web_lock:
            if len(_admin_cache) > 200:
                _admin_cache.clear()
            _admin_cache[key] = (now + ttl, ok, reason)
    return ok, (None if ok else reason)


def _with_admin(params: dict, ip: str, action) -> tuple[int, dict]:
    admin, error = web_check_admin(str(params.get("_auth", "")), ip)
    if error:  # a token was sent but is not valid: say so instead of quietly treating the admin as a visitor
        return 401, {"error": error}
    return action(admin)


def _job_update(job_id: str, **fields) -> None:
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id].update(fields)


def _new_job(symbol: str, now: float, rid: int | None = None) -> str:
    job_id = secrets.token_urlsafe(8)
    _jobs[job_id] = {"symbol": symbol, "status": "queued", "step": 0, "total": 6, "message": "Waiting for another run to finish...",
                     "created": now, "signal": None, "post": None, "weak": False, "posted": False, "result": None, "error": None, "rid": rid}
    return job_id


def _finish_job(job_id: str, symbol: str, signal: dict, cache: bool = True) -> None:
    row = {**signal, "created": signal["generated_at"]}
    if cache:
        _web_cache[symbol] = (time.time(), signal)
    _job_update(job_id, status="done", step=6, message="Done", signal=signal,
                post=agent_store.to_post(row), weak=bool(signal["alternative"]))


def _refund_job(job_id: str) -> None:
    with _jobs_lock:
        rid = (_jobs.get(job_id) or {}).get("rid")
    agent_store.refund_request(rid)


def _run_job(job_id: str, symbol: str, admin: bool = False) -> None:
    def progress(step: int, total: int, message: str) -> None:
        _job_update(job_id, status="running", step=step, total=total, message=message)

    try:
        signal = _run_agent(symbol, timeout=180, progress=progress)
    except AgentBusy as exc:
        _job_update(job_id, status="error", error=str(exc))
        _refund_job(job_id)
        return
    except Exception as exc:
        logger.warning("Web agent run failed for %s: %s", symbol, exc)
        _job_update(job_id, status="error", error=(str(exc)[:300] or "Could not get a signal for that pair."))
        _refund_job(job_id)
        return
    _finish_job(job_id, symbol, signal, cache=not admin)  # an admin's unposted signal is not offered to visitors


def _allow_web_run(ip: str, now: float) -> bool:
    with _web_lock:
        window = now - 3600
        mine = [t for t in _web_runs.get(ip, []) if t > window]
        everyone = sum(1 for times in _web_runs.values() for t in times if t > window)
        allowed = len(mine) < WEB_RUNS_PER_IP and everyone < WEB_RUNS_PER_HOUR
        if allowed:
            mine.append(now)
        _web_runs[ip] = mine
        return allowed


def web_start(pair: str, ip: str, admin: bool = False, client: str = "") -> tuple[int, dict]:
    """A visitor entered a pair: start the agent in the background and return a job id to poll."""
    symbol = agent_store.clean_pair(pair)
    if not symbol:
        return 400, {"error": "Enter a pair like BTC, SOL or ETHUSDT."}
    now = time.time()
    rid = None
    if not admin:  # visitors get DAILY_LIMIT signals per 24 hours; after that they are sent to the premium page
        who = client if _CLIENT_ID.match(client or "") else f"ip:{ip}"
        if not agent_store.allow_request(who, ip, DAILY_LIMIT, DAILY_LIMIT_IP, now):
            return 429, {"error": "limit", "limit": True, "redirect": "premium.html"}
        rid = agent_store.record_request(who, ip, now)
    posted = None if admin else agent_store.latest_for_symbol(symbol, WEB_CACHE_SECONDS)
    if posted:  # already on the dashboard from the last 15 minutes
        return 200, {"already_posted": True, "age_seconds": int(now - posted["created"]), "post": agent_store.to_post(posted)}
    with _jobs_lock:
        for key in [k for k, j in _jobs.items() if now - j["created"] > WEB_JOB_TTL]:
            del _jobs[key]
        cached = None if admin else _web_cache.get(symbol)
        if cached and now - cached[0] < WEB_CACHE_SECONDS:  # generated a moment ago: reuse it, no new run
            job_id = _new_job(symbol, now)
            _jobs[job_id]["created"] = now
            reuse = cached[1]
        else:
            reuse = None
    if reuse is not None:
        _finish_job(job_id, symbol, reuse, cache=False)
        return 202, {"job": job_id}
    if not admin and not _allow_web_run(ip, now):
        agent_store.refund_request(rid)
        return 429, {"error": "Too many requests. Please try again later."}
    with _jobs_lock:
        if sum(1 for j in _jobs.values() if j["status"] in ("queued", "running")) >= WEB_MAX_QUEUE:
            agent_store.refund_request(rid)
            return 503, {"error": "The signal service is busy right now. Please try again in a minute."}
        job_id = _new_job(symbol, now, rid)
    threading.Thread(target=_run_job, args=(job_id, symbol, admin), name=f"agent-{symbol}", daemon=True).start()
    return 202, {"job": job_id}


def web_status(job_id: str) -> tuple[int, dict]:
    now = time.time()
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return 404, {"error": "That run has expired. Please generate again."}
        out = {"status": job["status"], "step": job["step"], "total": job["total"], "message": job["message"],
               "elapsed": int(now - job["created"])}
        if job["status"] == "done":
            out.update(post=job["post"], weak=job["weak"], posted=job["posted"])
        if job["status"] == "error":
            out["error"] = job["error"]
    return 200, out


def web_publish(job_id: str, ip: str, admin: bool = False, notify=None) -> tuple[int, dict]:
    """Confirmed: save the signal and post it to the dashboard feed. Visitors also message the bot users;
    the admin chooses with `notify` (true = message them, false = dashboard only)."""
    if notify is not None and not admin:
        return 403, {"error": "Only the admin can choose who receives a signal."}
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job["status"] != "done":
            return 404, {"error": "That signal is no longer available. Please generate it again."}
        if job["posted"]:
            return (200, job["result"]) if job["result"] else (409, {"error": "This signal is already being posted."})
        job["posted"] = True  # claim it so a double click cannot post twice
        signal = job["signal"]
    weak = bool(signal["alternative"])
    fresh = not weak and not agent_store.is_duplicate(signal)
    row = agent_store.save_signal(signal)
    post = agent_store.to_post(row)
    mirrored = agent_store.mirror_to_github([post])
    notified, broadcast = 0, False
    if bool(notify) if notify is not None else (fresh or (weak and BROADCAST_WEAK)):
        notified = len(agent_store.active_subscribers())
        broadcast = _schedule_broadcast(agent_store.format_text(row))
    result = {"ok": True, "post": post, "posted": mirrored, "weak": weak, "broadcast": broadcast, "notified": notified}
    _job_update(job_id, result=result)
    return 200, result


def _allow_vote(ip: str, now: float) -> bool:
    with _web_lock:
        recent = [t for t in _vote_runs.get(ip, []) if t > now - 3600]
        allowed = len(recent) < VOTE_LIMIT_PER_IP
        if allowed:
            recent.append(now)
        _vote_runs[ip] = recent
        return allowed


def web_votes(ids: str) -> tuple[int, dict]:
    wanted = [i for i in str(ids).split(",")[:60] if _VOTE_ID.match(i)]
    return 200, {"counts": agent_store.vote_counts(wanted)}


def web_vote(params: dict, ip: str) -> tuple[int, dict]:
    signal_id, voter = str(params.get("id", "")), str(params.get("voter", ""))
    vote = {"up": 1, "down": -1, "none": 0}.get(str(params.get("vote", "")))
    if not _VOTE_ID.match(signal_id) or not _VOTER_ID.match(voter) or vote is None:
        return 400, {"error": "Invalid vote."}
    if not _allow_vote(ip, time.time()):
        return 429, {"error": "Too many votes. Please try again later."}
    agent_store.set_vote(signal_id, voter, vote)
    return 200, {"counts": agent_store.vote_counts([signal_id])[signal_id]}


def web_diagnose(admin: bool) -> tuple[int, dict]:
    if not admin:
        return 403, {"error": "Admin only. Open the ** panel and set up your GitHub token first."}
    import diagnostics

    return 200, {"checks": diagnostics.run_checks(), "origins": list(WEB_ORIGINS), "version": BOT_VERSION}


def _api_port() -> int | None:
    """Railway sets PORT. Without it the web API used to stay off silently; now it falls back to 8080."""
    if os.getenv("AGENT_API", "1") == "0":
        return None
    raw = os.getenv("PORT") or os.getenv("AGENT_API_PORT") or "8080"
    try:
        return int(raw)
    except ValueError:
        logger.warning("PORT=%r is not a number, so the web API is off.", raw)
        return None


def _log_setup_checks() -> None:
    try:
        import diagnostics

        for check in diagnostics.run_checks():
            if check["ok"]:
                logger.info("Setup check OK: %s: %s", check["name"], check["detail"])
            else:
                logger.warning("Setup check FAILED: %s: %s. %s", check["name"], check["detail"], check["hint"])
    except Exception:
        logger.exception("Setup checks could not run")


def web_routes() -> dict:
    """What the website may ask the bot to do (see agent_api.py)."""
    return {
        ("POST", "/generate"): lambda params, ip: _with_admin(params, ip, lambda admin: web_start(str(params.get("pair", "")), ip, admin, str(params.get("client", "")))),
        ("GET", "/status"): lambda params, ip: web_status(str(params.get("id", ""))),
        ("POST", "/publish"): lambda params, ip: _with_admin(params, ip, lambda admin: web_publish(str(params.get("job", "")), ip, admin, params.get("notify"))),
        ("GET", "/votes"): lambda params, ip: web_votes(params.get("ids", "")),
        ("POST", "/vote"): lambda params, ip: web_vote(params, ip),
        ("GET", "/diagnose"): lambda params, ip: _with_admin(params, ip, web_diagnose),
    }


async def _post_init(application: Application) -> None:
    global WEB_LOOP, WEB_BOT
    WEB_LOOP = asyncio.get_running_loop()
    WEB_BOT = application.bot


async def agent_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    rows = await asyncio.to_thread(agent_store.recent_signals, 10)
    await message.reply_text(
        agent_store.format_list(rows) if rows else "The agent has not generated a signal yet.",
        reply_markup=home_keyboard(),
    )


PENDING_TTL = 60 * 60
_pending_signals: dict[str, dict] = {}  # token -> {"signal", "time"}: generated, waiting for the admin's decision


def _agent_choice_keyboard(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Post to dashboard", callback_data=f"apd:{token}")],
        [InlineKeyboardButton("Post + message bot users", callback_data=f"apa:{token}")],
        [InlineKeyboardButton("Discard", callback_data=f"apx:{token}")],
    ])


def _after_agent_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Run another", callback_data="admin_agent")],
        [InlineKeyboardButton("Admin panel", callback_data="admin")],
    ])


async def _edit_quietly(message, text: str, **kwargs) -> None:
    try:
        await message.edit_text(text, **kwargs)
    except TelegramError:  # "message is not modified", flood limits...
        logger.debug("Could not edit message", exc_info=True)


async def start_agent_run(message, context: ContextTypes.DEFAULT_TYPE, raw_symbol: str) -> None:
    """Admin: run the agent on a symbol, show live progress, show the signal, then ask whether to post it."""
    symbol = agent_store.clean_pair(raw_symbol)
    if not symbol:
        await message.reply_text("Enter a pair like BTC, SOL or ETHUSDT.")
        return
    lock = _agent_lock_for_loop()
    if lock.locked():
        await message.reply_text("Busy with another request. Try again in a minute.")
        return
    context.user_data.pop("awaiting", None)
    status = await message.reply_text(f"Loading top trader signal for {symbol}\nStep 0 of 6: starting...")
    loop = asyncio.get_running_loop()
    edits = asyncio.Lock()  # progress edits and the final result are applied one at a time, in order
    state = {"done": False, "last": 0.0}

    async def show(text: str) -> None:
        async with edits:
            if not state["done"]:
                await _edit_quietly(status, text)

    def progress(step: int, total: int, text: str) -> None:  # called from the worker thread
        now = time.monotonic()
        if now - state["last"] < 0.8:  # Telegram limits how fast one message can be edited
            return
        state["last"] = now
        asyncio.run_coroutine_threadsafe(show(f"Loading top trader signal for {symbol}\nStep {step} of {total}: {text}..."), loop)

    async with lock:
        try:
            signal = await asyncio.to_thread(_run_agent, symbol, None, progress)
        except Exception as exc:
            logger.exception("Agent run failed")
            async with edits:
                state["done"] = True
                await _edit_quietly(status, f"Could not get a signal: {str(exc)[:300]}", reply_markup=_after_agent_keyboard())
            return
    async with edits:
        state["done"] = True
        now = time.time()
        for key in [k for k, v in _pending_signals.items() if now - v["time"] > PENDING_TTL]:
            del _pending_signals[key]
        token = secrets.token_urlsafe(6)
        _pending_signals[token] = {"signal": signal, "time": now}
        await _edit_quietly(
            status, agent_store.format_text(signal) + "\n\nPost this signal to the dashboard?",
            reply_markup=_agent_choice_keyboard(token),
        )


async def analyze_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin shortcut: /analyze SOL does the same as Run the agent in the admin panel."""
    message = update.effective_message
    if message is None:
        return
    if not is_admin(update.effective_user):
        await message.reply_text("This command is restricted to bot admins. Send /whoami to see why.")
        return
    if not context.args:
        await message.reply_text("Usage: /analyze SOL (or SOLUSDT)")
        return
    await start_agent_run(message, context, context.args[0])


async def agent_scan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Every few minutes: run the agent on the watchlist and save each new real signal."""
    lock = _agent_lock_for_loop()
    if lock.locked():
        return
    async with lock:
        fresh = []
        for symbol in AGENT_SYMBOLS:
            try:
                signal = await asyncio.to_thread(_run_agent, symbol)
            except Exception:
                logger.exception("Agent scan failed for %s", symbol)
                continue
            if signal["alternative"] or await asyncio.to_thread(agent_store.is_duplicate, signal):
                continue
            fresh.append(signal)
        if not fresh:
            return
        try:
            rows = await asyncio.to_thread(_save_and_mirror, fresh)
        except Exception:
            logger.exception("Could not save agent signals")
            return
    if AGENT_CHAT_ID:
        for row in rows:
            try:
                await context.bot.send_message(AGENT_CHAT_ID, agent_store.format_text(row))
            except TelegramError:
                logger.exception("Could not post agent signal to %s", AGENT_CHAT_ID)


async def publish_signal(
    update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str
) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    if not is_admin(user):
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
    if not (SUPER_ADMIN_USERNAMES or SUPER_ADMIN_IDS or ADMIN_USER_IDS):
        logger.warning("Neither SUPER_ADMIN_USER_NAME nor ADMIN_USER_IDS is set: nobody can use the admin tools.")
    else:
        logger.info("Admin setup: %d username(s), %d id(s)", len(SUPER_ADMIN_USERNAMES),
                    len(SUPER_ADMIN_IDS | ADMIN_USER_IDS))
    logger.info("Bot version %s starting", BOT_VERSION)
    init_db()
    agent_store.init_table()
    application = Application.builder().token(token).post_init(_post_init).concurrent_updates(True).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("btc", btc_command))
    application.add_handler(CommandHandler("ai", btc_command))
    application.add_handler(CommandHandler("whoami", whoami_command))
    application.add_handler(CommandHandler("agent", agent_command))
    application.add_handler(CommandHandler("stop", stop_command))
    application.add_handler(CommandHandler("analyze", analyze_command))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CommandHandler("publish_free", publish_free))
    application.add_handler(CommandHandler("publish_premium", publish_premium))
    application.add_handler(CallbackQueryHandler(handle_button))
    application.add_handler(MessageHandler(filters.Document.ALL, admin_document))
    application.add_handler(MessageHandler((filters.PHOTO | filters.TEXT) & ~filters.COMMAND, admin_message))
    api_port = _api_port()
    if api_port:
        import agent_api

        try:
            agent_api.start(api_port, web_routes(), WEB_ORIGINS)
            logger.info("Web API is on port %s. Check https://<your bot domain>/health in a browser.", api_port)
        except OSError:
            logger.exception("Could not start the web API on port %s", api_port)
        threading.Thread(target=_log_setup_checks, name="setup-checks", daemon=True).start()
    if AGENT_AUTOSCAN and AGENT_SYMBOLS:
        if application.job_queue is not None:
            application.job_queue.run_repeating(agent_scan_job, interval=AGENT_SCAN_MINUTES * 60, first=60, name="agent-scan")
        else:
            logger.warning("Install python-telegram-bot[job-queue] to enable the automatic agent scan.")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
