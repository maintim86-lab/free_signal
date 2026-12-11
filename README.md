# free_signal

A Telegram bot starter for publishing free crypto watchlists and premium signals, with configurable premium-access and donation links. It does not generate trading advice or execute trades: an authorized admin supplies each signal, and the bot makes the latest one available to users.

## Features

- Telegram `/start` menu with free signals, premium signals, and an optional donate button.
- Admin-only `/publish_free` and `/publish_premium` commands.
- SQLite storage for the latest free and premium signal.
- Premium access checked against membership in a configured Telegram channel.
- Optional external checkout/invite link for premium access and donation URL.

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy its token.
2. Use Python 3.10 or later. Create a virtual environment and install dependencies:

   ```sh
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env` and set the variables. Export them in your shell (or configure them in your hosting platform); the bot does not load `.env` automatically.
4. Add the bot to the premium channel. Configure `PREMIUM_CHAT_ID`; the bot needs permission to check channel members. Set `PREMIUM_URL` to your checkout or invite URL and `DONATION_URL` to your donation page. These links are optional.
5. Set `ADMIN_USER_IDS` to one or more trusted numeric Telegram user IDs, then run:

   ```sh
   python bot.py
   ```

The SQLite database is created at `DATABASE_PATH` (default: `free_signal.sqlite3`). Keep this file on persistent storage when hosting the bot.

## Publishing signals

In a private chat with the bot, an authorized admin can send:

```text
/publish_free BTC and ETH are on the watchlist. Review your own risk before trading.
/publish_premium Example premium watchlist update.
```

The bot replaces the previous signal of that type. Users can open the latest signal using the corresponding menu button. Signal text is not automatically sent to users or a channel.

## Tests

```sh
python -m unittest discover -s tests
```

## Risk notice

Crypto assets are volatile and may result in loss of capital. Signals and watchlists are informational only, are not financial advice, and are not guarantees of future performance. Users should do their own research and understand the risks before trading.
