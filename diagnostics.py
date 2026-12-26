"""Plain-words checks for why the agent or the website feed might not be working.

Used by the admin panel's "Check setup" button (GET /diagnose) and logged once when the bot starts.
"""
from __future__ import annotations

import importlib.util
import os
from concurrent.futures import ThreadPoolExecutor

import agent_store

TIMEOUT = 8


def _get(url: str, headers: dict | None = None, params: dict | None = None):
    import requests

    return requests.get(url, headers=headers, params=params, timeout=TIMEOUT)


def _probe(name: str, url: str, params: dict | None, valid) -> tuple[str, bool, str]:
    try:
        response = _get(url, headers={"User-Agent": "free-signals-agent"}, params=params)
        if response.status_code != 200:
            blocked = " (blocked from this server's region)" if response.status_code in (403, 451) else ""
            return name, False, f"HTTP {response.status_code}{blocked}"
        return (name, True, "reachable") if valid(response.json()) else (name, False, "answered, but with no data")
    except Exception as exc:  # DNS, timeouts, refused connections
        return name, False, f"{type(exc).__name__}"


def _sources() -> list[tuple]:
    binance = os.getenv("BINANCE_FAPI", "https://fapi.binance.com").split(",")[0].strip().rstrip("/")
    bybit = os.getenv("BYBIT_API", "https://api.bybit.com").rstrip("/")
    gate = os.getenv("GATE_API", "https://api.gateio.ws").rstrip("/")
    coinbase = os.getenv("COINBASE_API", "https://api.exchange.coinbase.com").rstrip("/")
    return [
        ("Binance", f"{binance}/fapi/v1/klines", {"symbol": "BTCUSDT", "interval": "15m", "limit": 1}, lambda d: bool(d)),
        ("Bybit", f"{bybit}/v5/market/kline", {"category": "linear", "symbol": "BTCUSDT", "interval": "15", "limit": 1}, lambda d: d.get("retCode") == 0),
        ("Gate.io", f"{gate}/api/v4/futures/usdt/candlesticks", {"contract": "BTC_USDT", "interval": "15m", "limit": 1}, lambda d: bool(d)),
        ("Coinbase (spot)", f"{coinbase}/products/BTC-USD/candles", {"granularity": 900}, lambda d: bool(d)),
    ]


def run_checks() -> list[dict]:
    checks: list[dict] = []

    missing = [m for m in ("numpy", "pandas", "sklearn", "requests") if importlib.util.find_spec(m) is None]
    checks.append({
        "name": "Agent packages", "ok": not missing, "detail": "installed" if not missing else "missing: " + ", ".join(missing),
        "hint": "Make sure requirements.txt is deployed (pandas, numpy, scikit-learn, requests) and the build succeeded.",
    })

    if "requests" in missing:
        results = [(name, False, "requests is not installed") for name, *_ in _sources()]
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda s: _probe(*s), _sources()))
    working = [name for name, ok, _ in results if ok]
    checks.append({
        "name": "Price data", "ok": bool(working), "detail": "; ".join(f"{name}: {detail}" for name, _, detail in results),
        "hint": "No exchange is reachable from the bot's server, so the agent has no data. Redeploy the bot in another region "
                "(Railway: Settings, Deploy, Region, for example Europe or Asia).",
    })

    repo, token = agent_store.GITHUB_REPO, agent_store.GITHUB_TOKEN
    if not repo:
        checks.append({"name": "Website feed (GitHub)", "ok": False, "detail": "GITHUB_REPO is not set",
                       "hint": "Set GITHUB_REPO=owner/repo on the bot. It is also needed to recognise you as admin."})
    elif not token:
        checks.append({"name": "Website feed (GitHub)", "ok": False, "detail": "GITHUB_TOKEN is not set",
                       "hint": "Set GITHUB_TOKEN (Contents: read and write) on the bot, or signals stay in the bot only."})
    else:
        try:
            response = _get(f"https://api.github.com/repos/{repo}", headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
            if response.status_code != 200:
                detail, ok = f"GitHub answered HTTP {response.status_code} for {repo}", False
            elif not (response.json().get("permissions") or {}).get("push"):
                detail, ok = f"the token can see {repo} but cannot write to it", False
            else:
                detail, ok = f"the token can write to {repo} (branch {agent_store.GITHUB_BRANCH})", True
        except Exception as exc:
            detail, ok = f"could not reach GitHub ({type(exc).__name__})", False
        checks.append({"name": "Website feed (GitHub)", "ok": ok, "detail": detail,
                       "hint": "Use a token that has Contents: read and write on exactly this repository, and check GITHUB_REPO is owner/repo."})

    try:
        users = len(agent_store.active_subscribers())
        checks.append({"name": "Bot users", "ok": True, "detail": f"{users} active. Users are added when they send /start or press a button.", "hint": ""})
    except Exception:
        checks.append({"name": "Bot users", "ok": False, "detail": "the database could not be read", "hint": "Check DATABASE_PATH and the volume."})
    return checks
