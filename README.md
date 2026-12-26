# free_signal

A crypto market-watch project with a live web dashboard and a Telegram bot for publishing free watchlists and premium signals. The bot does not generate trading advice or execute trades: an authorized admin supplies each signal, and the bot makes the latest one available to users.

## Live web app

The static dashboard displays live BTC, ETH, and SOL spot prices in USD, plus 24-hour price changes. It uses Coinbase's public REST API for opening prices and Coinbase's public WebSocket ticker feed for live updates. The dashboard also estimates altcoin market capitalization from CoinGecko global market-cap and BTC-dominance data, and scans Binance Spot and USDⓈ-M Perpetual markets for the top gainer since midnight UTC-5. The Binance scan ranks the 100 highest-volume eligible USDT pairs and refreshes every five minutes; the altcoin index refreshes every minute. The page reconnects automatically if the WebSocket disconnects; no API key or build step is required.

Run it locally from the project root:

```sh
python -m http.server 8000
```

Then open <http://localhost:8000>. It can also be hosted as a static site, for example with GitHub Pages using the repository root as the publishing source.

## Website and agent on one server

`python server.py` serves the site and, when `TELEGRAM_BOT_TOKEN` is set, also runs `bot.py` and passes the agent requests on to it. Do not run a second copy of the bot with the same token.

## Telegram bot

The Telegram bot supports free and premium signal viewing, admin-only signal publishing, premium-channel membership checks, and optional external premium-access and donation links.

### Setup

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

### Publishing signals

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

Crypto assets are volatile and may result in loss of capital. Signals, watchlists, and market prices are informational only, are not financial advice, and are not guarantees of future performance. Users should do their own research and understand the risks before trading.
