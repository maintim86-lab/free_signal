"""Saves every signal that is generated, formats it, and mirrors it to the website.

SQLite keeps the full history for the bot. The website reads data/agent-signals.json from your GitHub repo,
which is updated through the GitHub contents API when GITHUB_TOKEN and GITHUB_REPO are set.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path

logger = logging.getLogger(__name__)

DATABASE_PATH = Path(os.getenv("DATABASE_PATH", "free_signal.sqlite3"))
def _clean(value: str) -> str:
    """Railway variables often arrive with quotes or stray spaces."""
    return str(value or "").strip().strip("\"'").strip()


def _clean_repo(value: str) -> str:
    """Accepts owner/repo as well as https://github.com/owner/repo(.git)/ and similar."""
    repo = _clean(value)
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if repo.lower().startswith(prefix):
            repo = repo[len(prefix):]
    return repo.strip("/").removesuffix(".git").strip("/")


GITHUB_TOKEN = _clean(os.getenv("GITHUB_TOKEN", ""))
GITHUB_REPO = _clean_repo(os.getenv("GITHUB_REPO", ""))
GITHUB_BRANCH = _clean(os.getenv("GITHUB_BRANCH", "main")) or "main"
SIGNALS_PATH = os.getenv("AGENT_SIGNALS_PATH", "data/agent-signals.json").strip()
COOLDOWN_SECONDS = int(os.getenv("AGENT_COOLDOWN_MINUTES", "120")) * 60


def init_table(db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS agent_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                interval TEXT NOT NULL,
                direction TEXT NOT NULL,
                alternative INTEGER NOT NULL DEFAULT 0,
                confidence REAL NOT NULL,
                entry REAL NOT NULL,
                tp REAL NOT NULL,
                sl REAL NOT NULL,
                atr REAL,
                source TEXT,
                backtest TEXT,
                created INTEGER NOT NULL
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS request_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                who TEXT NOT NULL,
                ip TEXT NOT NULL,
                ts INTEGER NOT NULL
            )"""
        )
        connection.execute("CREATE INDEX IF NOT EXISTS request_log_who ON request_log (who, ts)")
        connection.execute(
            """CREATE TABLE IF NOT EXISTS votes (
                signal_id TEXT NOT NULL,
                voter TEXT NOT NULL,
                vote INTEGER NOT NULL,
                created INTEGER NOT NULL,
                PRIMARY KEY (signal_id, voter)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS subscribers (
                chat_id INTEGER PRIMARY KEY,
                active INTEGER NOT NULL DEFAULT 1,
                joined INTEGER NOT NULL
            )"""
        )


def _row(record: sqlite3.Row) -> dict:
    row = dict(record)
    row["alternative"] = bool(row["alternative"])
    row["backtest"] = json.loads(row["backtest"]) if row.get("backtest") else None
    return row


def save_signal(sig: dict, db_path: Path = DATABASE_PATH) -> dict:
    created = int(sig.get("generated_at") or time.time())
    with sqlite3.connect(db_path) as connection:
        cursor = connection.execute(
            """INSERT INTO agent_signals
               (symbol, interval, direction, alternative, confidence, entry, tp, sl, atr, source, backtest, created)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (sig["symbol"], sig.get("interval", "15m"), sig["direction"], int(bool(sig.get("alternative"))),
             sig["confidence"], sig["entry"], sig["tp"], sig["sl"], sig.get("atr"), sig.get("source"),
             json.dumps(sig.get("backtest")), created),
        )
        connection.row_factory = sqlite3.Row
        record = connection.execute("SELECT * FROM agent_signals WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return _row(record)


def recent_signals(limit: int = 5, db_path: Path = DATABASE_PATH) -> list[dict]:
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        records = connection.execute("SELECT * FROM agent_signals ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_row(record) for record in records]


def is_duplicate(sig: dict, db_path: Path = DATABASE_PATH, now: float | None = None) -> bool:
    """True if the same symbol already got a real (non-alternative) signal in this direction recently."""
    cutoff = int(now or time.time()) - COOLDOWN_SECONDS
    with sqlite3.connect(db_path) as connection:
        found = connection.execute(
            "SELECT 1 FROM agent_signals WHERE symbol = ? AND direction = ? AND alternative = 0 AND created >= ? LIMIT 1",
            (sig["symbol"], sig["direction"], cutoff),
        ).fetchone()
    return found is not None


# ---------------------------------------------------------------- formatting
def _price(value: float) -> str:
    value = float(value)
    return f"{value:.1f}" if value >= 1000 else f"{value:.3f}" if value >= 1 else f"{value:.5f}" if value >= 0.01 else f"{value:.8f}"


def _utc(timestamp: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(timestamp))


def _backtest_line(backtest: dict | None) -> str:
    if not backtest:
        return "Backtest: not enough history."
    if backtest.get("hit_rate") is None:
        return f"Backtest ({backtest['days']}d): no LONG/SHORT calls were made."
    return (f"Backtest ({backtest['days']}d holdout): {backtest['hit_rate']}% of {backtest['calls']} calls "
            f"hit their target first (about {backtest['chance']}% by chance).")


def targets(entry: float, tp: float) -> tuple[float, float, float]:
    """TP1 is the agent's own target (1.5 ATR from the entry). TP2 and TP3 extend it to 2.5 and 3.5 ATR."""
    atr = abs(tp - entry) / 1.5
    sign = 1 if tp >= entry else -1
    return tp, entry + sign * 2.5 * atr, entry + sign * 3.5 * atr


def _pair(symbol: str) -> str:
    return f"{symbol[:-4]}/USDT" if symbol.endswith("USDT") else symbol


def format_text(sig: dict) -> str:
    buy = sig["direction"] == "LONG"
    tp1, tp2, tp3 = targets(sig["entry"], sig["tp"])
    lines = [
        f"TOP TRADER SIGNAL: {_pair(sig['symbol'])}",
        f"Direction  : {'BUY' if buy else 'SELL'}" + ("  [weak: no clear setup]" if sig.get("alternative") else ""),
        f"Timeframe  : {sig.get('interval', '15m')}",
        f"Entry      : {_price(sig['entry'])}",
        f"TP1        : {_price(tp1)}",
        f"TP2        : {_price(tp2)}",
        f"TP3        : {_price(tp3)}",
        f"Stop loss  : {_price(sig['sl'])}",
        f"Confidence : {sig['confidence']:.2f}%",
        f"Data       : {sig['source']}" if sig.get("source") else "Data       : n/a",
        _backtest_line(sig.get("backtest")),
        "Confidence is a strength score, not a win rate. Not financial advice.",
    ]
    return "\n".join(lines)


def format_list(rows: list[dict]) -> str:
    out = ["Latest Top Trader Signals"]
    for row in rows:
        buy = row["direction"] == "LONG"
        out.append(
            f"\n{'🟢' if buy else '🔴'} {_pair(row['symbol'])} {'BUY' if buy else 'SELL'}{' (weak)' if row['alternative'] else ''}"
            f" · {row['confidence']:.1f}% · {_utc(row['created'])}\n"
            f"Entry {_price(row['entry'])} | TP {_price(row['tp'])} | SL {_price(row['sl'])}"
        )
    return "\n".join(out)


def to_post(row: dict) -> dict:
    """The website's signal card format (see posts.js)."""
    buy = row["direction"] == "LONG"
    base = row["symbol"][:-4] if row["symbol"].endswith("USDT") else row["symbol"]
    tp1, tp2, tp3 = targets(row["entry"], row["tp"])
    body = (
        f"Top trader signal on the {row.get('interval', '15m')} chart. TP1, TP2 and TP3 are 1.5, 2.5 and 3.5 ATR from the entry and "
        "the stop loss is 1.0 ATR. " + ("No clear setup right now, so this is only the stronger side. " if row["alternative"] else "")
        + _backtest_line(row.get("backtest")) + (f" Price data: {row['source']}." if row.get("source") else "") + " Not financial advice."
    )
    return {
        "id": f"ai-{row['symbol']}-{row['created']}", "kind": "signal", "auto": True, "label": "Top Trader",
        "title": f"{base} {'BUY' if buy else 'SELL'}" + (" (weak)" if row["alternative"] else ""),
        "pair": _pair(row["symbol"]), "timeframe": row.get("interval", "15m"),
        "coin": base.replace("1000", "", 1) if base.startswith("1000") else base,
        "direction": "long" if buy else "short", "time": _utc(row["created"]),
        "price": _price(row["entry"]), "tp1": _price(tp1), "tp2": _price(tp2), "tp3": _price(tp3), "sl": _price(row["sl"]),
        "strength": f"{row['confidence']:.1f}%", "strengthLabel": "Confidence",
        "body": body, "created": row["created"], "alternative": row["alternative"],
    }


# ---------------------------------------------------------------- website mirror
def mirror_to_github(posts: list[dict], max_items: int = 200) -> bool:
    """Prepend `posts` to data/agent-signals.json in the repo. Returns False (and logs) if it cannot."""
    if not (GITHUB_TOKEN and GITHUB_REPO):
        logger.info("GITHUB_TOKEN / GITHUB_REPO not set: signals are saved in the bot only.")
        return False
    import requests

    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{SIGNALS_PATH}"
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {GITHUB_TOKEN}"}
    for attempt in range(3):
        try:
            current = requests.get(url, params={"ref": GITHUB_BRANCH}, headers=headers, timeout=20)
            if current.status_code == 404:
                existing, sha = [], None
            else:
                current.raise_for_status()
                data = current.json()
                existing, sha = json.loads(base64.b64decode(data["content"])), data["sha"]
            new_ids = {post["id"] for post in posts}
            merged = (posts + [p for p in existing if p.get("id") not in new_ids])[:max_items]
            body = {
                "message": "Top trader signals",
                "content": base64.b64encode(json.dumps(merged, indent=2).encode()).decode(),
                "branch": GITHUB_BRANCH,
            }
            if sha:
                body["sha"] = sha
            put = requests.put(url, headers=headers, json=body, timeout=20)
            if put.status_code in (409, 422) and attempt < 2:
                continue
            put.raise_for_status()
            return True
        except Exception:
            logger.exception("Could not update %s on GitHub", SIGNALS_PATH)
    return False


# ---------------------------------------------------------------- web requests and subscribers
def clean_pair(raw: str) -> str | None:
    """"sol", "SOL-USDT", "eth/usdt" -> "SOLUSDT" ...; None if it does not look like a pair."""
    clean = re.sub(r"[-_/\s]", "", str(raw or "").upper())
    if not re.fullmatch(r"[A-Z0-9]{2,15}", clean) or clean.isdigit():
        return None
    return clean if clean.endswith("USDT") else clean + "USDT"


def latest_for_symbol(symbol: str, max_age: int, db_path: Path = DATABASE_PATH, now: float | None = None) -> dict | None:
    cutoff = int(now or time.time()) - max_age
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        record = connection.execute(
            "SELECT * FROM agent_signals WHERE symbol = ? AND created >= ? ORDER BY id DESC LIMIT 1", (symbol, cutoff)
        ).fetchone()
    return _row(record) if record else None


def add_subscriber(chat_id: int, resubscribe: bool = False, db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT OR IGNORE INTO subscribers (chat_id, active, joined) VALUES (?, 1, ?)", (chat_id, int(time.time()))
        )
        if resubscribe:
            connection.execute("UPDATE subscribers SET active = 1 WHERE chat_id = ?", (chat_id,))


def set_active(chat_id: int, active: bool, db_path: Path = DATABASE_PATH) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE subscribers SET active = ? WHERE chat_id = ?", (int(active), chat_id))


def active_subscribers(db_path: Path = DATABASE_PATH) -> list[int]:
    with sqlite3.connect(db_path) as connection:
        return [row[0] for row in connection.execute("SELECT chat_id FROM subscribers WHERE active = 1 ORDER BY joined")]


# ---------------------------------------------------------------- thumbs up / down on signals
def set_vote(signal_id: str, voter: str, vote: int, db_path: Path = DATABASE_PATH) -> None:
    """vote: 1 = thumbs up, -1 = thumbs down, 0 = take the vote back. One vote per voter per signal."""
    with sqlite3.connect(db_path) as connection:
        if vote == 0:
            connection.execute("DELETE FROM votes WHERE signal_id = ? AND voter = ?", (signal_id, voter))
        else:
            connection.execute(
                """INSERT INTO votes (signal_id, voter, vote, created) VALUES (?, ?, ?, ?)
                   ON CONFLICT(signal_id, voter) DO UPDATE SET vote = excluded.vote""",
                (signal_id, voter, vote, int(time.time())),
            )


def vote_counts(ids: list[str], db_path: Path = DATABASE_PATH) -> dict[str, dict]:
    counts = {signal_id: {"up": 0, "down": 0} for signal_id in ids}
    if not ids:
        return counts
    with sqlite3.connect(db_path) as connection:
        marks = ",".join("?" * len(ids))
        for signal_id, vote, total in connection.execute(
            f"SELECT signal_id, vote, COUNT(*) FROM votes WHERE signal_id IN ({marks}) GROUP BY signal_id, vote", ids
        ):
            counts[signal_id]["up" if vote > 0 else "down"] = total
    return counts


# ---------------------------------------------------------------- daily limit on signal requests
DAY = 86400


def allow_request(who: str, ip: str, limit: int, ip_limit: int, now: float | None = None, db_path: Path = DATABASE_PATH) -> bool:
    """True while this visitor has made fewer than `limit` requests in the last 24 hours.
    `ip_limit` is a looser cap per network address, so clearing the browser's storage does not give unlimited tries."""
    since = int(now or time.time()) - DAY
    with sqlite3.connect(db_path) as connection:
        mine = connection.execute("SELECT COUNT(*) FROM request_log WHERE who = ? AND ts > ?", (who, since)).fetchone()[0]
        network = connection.execute("SELECT COUNT(*) FROM request_log WHERE ip = ? AND ts > ?", (ip, since)).fetchone()[0]
    return mine < limit and network < ip_limit


def record_request(who: str, ip: str, now: float | None = None, db_path: Path = DATABASE_PATH) -> int:
    stamp = int(now or time.time())
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM request_log WHERE ts < ?", (stamp - 3 * DAY,))
        return int(connection.execute("INSERT INTO request_log (who, ip, ts) VALUES (?, ?, ?)", (who, ip, stamp)).lastrowid)


def refund_request(request_id: int | None, db_path: Path = DATABASE_PATH) -> None:
    """A request that produced no signal (an error, or the service was busy) does not count against the visitor."""
    if request_id is None:
        return
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM request_log WHERE id = ?", (request_id,))
