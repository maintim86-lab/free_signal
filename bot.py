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
            {"coin": "SOL", "content": "Any ready-made AI signal text goes here."},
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
    lines = [f"{coin} {timeframe} AI SIGNAL"]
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
        return [], notes + ["The AI signals come to more than 3800 characters. Split the file."]
    return items, notes


# ---------------------------------------------------------------- keyboards and posts
def home_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("Free signals", callback_data="free")],
        [InlineKeyboardButton("Premium signals", callback_data="premium")],
        [InlineKeyboardButton("AI signals", callback_data="btc")],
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
            [InlineKeyboardButton("Upload free/premium signals", callback_data="admin_upload")],
            [InlineKeyboardButton("Upload AI signals", callback_data="admin_ai")],
            [
                InlineKeyboardButton("Edit/delete posts", callback_data="admin_posts"),
                InlineKeyboardButton("Clear AI signals", callback_data="admin_ai_clear"),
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
    waiting = await message.reply_text("Loading AI signals, one moment...")
    text = await asyncio.to_thread(_btc_signal_text)
    await waiting.edit_text(text, reply_markup=home_keyboard())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(
            "Welcome to Free Signal. Choose an option below.",
            reply_markup=home_keyboard(),
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> No
