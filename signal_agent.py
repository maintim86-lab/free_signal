"""Signal agent: a Random Forest that looks for ATR-based long/short setups on Binance perpetuals.

Command line:  python signal_agent.py SOL      (or run it without arguments to be asked for a symbol)
Used by bot.py through generate_signal(); the result is a plain dict.
"""
from __future__ import annotations

import os
import sys
import time

import numpy as np
import pandas as pd
import requests
from sklearn.ensemble import RandomForestClassifier

INTERVAL = "15m"
HISTORY_DAYS = 60
HORIZON = 12  # bars a setup has to play out: +1.5 ATR before -1.0 ATR (long) or the reverse (short)
FEATURES = ["ma_trend", "rsi", "atr_pct"]
COLUMNS = ["open_time", "open", "high", "low", "close", "volume"]
BINANCE_URLS = [u.strip().rstrip("/") for u in os.getenv("BINANCE_FAPI", "https://fapi.binance.com").split(",") if u.strip()]
BYBIT_URL = os.getenv("BYBIT_API", "https://api.bybit.com").rstrip("/")
TESTNET_URL = "https://testnet.binancefuture.com"
ALLOW_TESTNET = os.getenv("ALLOW_TESTNET_DATA", "") == "1"  # testnet prices are not real market prices
BYBIT_INTERVAL = {"15m": "15", "1h": "60"}
INTERVAL_SECONDS = {"15m": 900, "1h": 3600}
GATE_URL = os.getenv("GATE_API", "https://api.gateio.ws").rstrip("/")
COINBASE_URL = os.getenv("COINBASE_API", "https://api.exchange.coinbase.com").rstrip("/")
STAGES = 6


class AgentError(Exception):
    """Raised with a readable message when no signal can be produced."""


def normalize_symbol(raw: str) -> str:
    clean = (raw or "").strip().upper()
    for char in "-_/ ":
        clean = clean.replace(char, "")
    if not clean:
        return "BTCUSDT"
    return clean if clean.endswith("USDT") else clean + "USDT"


# ---------------------------------------------------------------- market data
def _binance_history(base: str, symbol: str, interval: str, days: int) -> list:
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    rows: list = []
    while start < end:
        response = requests.get(
            f"{base}/fapi/v1/klines",
            params={"symbol": symbol, "interval": interval, "startTime": start, "limit": 1500},
            timeout=15,
        )
        if response.status_code != 200:
            raise AgentError(f"HTTP {response.status_code} {response.text[:80]}")
        batch = response.json()
        if not batch:
            break
        rows.extend(candle[:6] for candle in batch)
        start = batch[-1][6] + 1  # close_time + 1 = the next candle
        time.sleep(0.1)
    return rows


def _bybit_history(symbol: str, interval: str, days: int) -> list:
    end = int(time.time() * 1000)
    floor = end - days * 86_400_000
    rows: list = []
    while end > floor:
        response = requests.get(
            f"{BYBIT_URL}/v5/market/kline",
            params={"category": "linear", "symbol": symbol, "interval": BYBIT_INTERVAL[interval], "end": end, "limit": 1000},
            timeout=15,
        )
        data = response.json() if response.status_code == 200 else {}
        if response.status_code != 200 or data.get("retCode") != 0:
            raise AgentError(f"HTTP {response.status_code} {str(data.get('retMsg') or response.text)[:80]}")
        batch = data["result"]["list"]  # newest first
        if not batch:
            break
        rows.extend([int(c[0]), c[1], c[2], c[3], c[4], c[5]] for c in batch)
        end = int(batch[-1][0]) - 1
        time.sleep(0.1)
    return rows


def _gate_history(symbol: str, interval: str, days: int) -> list:
    """Gate.io USDT perpetuals: another source that is usually reachable from cloud hosts."""
    contract = f"{symbol[:-4] if symbol.endswith('USDT') else symbol}_USDT"
    step = INTERVAL_SECONDS[interval]
    end = int(time.time())
    start = end - days * 86_400
    rows: list = []
    while start < end:
        stop = min(start + 1900 * step, end)  # at most 2000 candles per request
        response = requests.get(
            f"{GATE_URL}/api/v4/futures/usdt/candlesticks",
            params={"contract": contract, "interval": interval, "from": start, "to": stop},
            timeout=15,
        )
        if response.status_code != 200:
            raise AgentError(f"HTTP {response.status_code} {response.text[:80]}")
        rows.extend([int(c["t"]) * 1000, c["o"], c["h"], c["l"], c["c"], c["v"]] for c in response.json())
        start = stop + 1
        time.sleep(0.1)
    return rows


def _coinbase_history(symbol: str, interval: str, days: int) -> list:
    """Coinbase spot (BASE-USD): the last resort. It works from the US but only covers coins Coinbase lists."""
    product = f"{symbol[:-4] if symbol.endswith('USDT') else symbol}-USD"
    step = INTERVAL_SECONDS[interval]
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    end = int(time.time())
    start = (end - days * 86_400) // step * step
    rows: list = []
    while start < end:
        stop = min(start + 299 * step, end)  # at most 300 candles per request
        response = requests.get(
            f"{COINBASE_URL}/products/{product}/candles",
            params={"granularity": step, "start": iso(start), "end": iso(stop)},
            headers={"User-Agent": "free-signals-agent"}, timeout=15,
        )
        if response.status_code != 200:
            raise AgentError(f"HTTP {response.status_code} {response.text[:80]}")
        rows.extend([int(c[0]) * 1000, c[3], c[2], c[1], c[4], c[5]] for c in response.json())  # [t, low, high, open, close, volume]
        start = stop + step
        time.sleep(0.15)
    return rows


def _frame(rows: list) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=COLUMNS)
    for column in COLUMNS[1:]:
        df[column] = df[column].astype(float)
    df["open_time"] = pd.to_datetime(df["open_time"].astype("int64"), unit="ms", utc=True)
    return df.drop_duplicates("open_time").sort_values("open_time").reset_index(drop=True)


def get_history(symbol: str, interval: str = INTERVAL, days: int = HISTORY_DAYS) -> tuple[pd.DataFrame, str]:
    sources = [("Binance", lambda base=base: _binance_history(base, symbol, interval, days)) for base in BINANCE_URLS]
    sources.append(("Bybit", lambda: _bybit_history(symbol, interval, days)))
    sources.append(("Gate.io", lambda: _gate_history(symbol, interval, days)))
    sources.append(("Coinbase (spot)", lambda: _coinbase_history(symbol, interval, days)))
    if ALLOW_TESTNET:
        sources.append(("Binance testnet", lambda: _binance_history(TESTNET_URL, symbol, interval, days)))
    problems = []
    for name, load in sources:
        try:
            rows = load()
            if len(rows) >= 400:
                return _frame(rows), name
            problems.append(f"{name}: only {len(rows)} candles")
        except Exception as exc:  # network errors, geo blocks, unknown symbols
            problems.append(f"{name}: {str(exc)[:80]}")
    raise AgentError(f"No market data for {symbol}. " + "; ".join(problems))


# ---------------------------------------------------------------- features and labels
def add_features(data: pd.DataFrame) -> pd.DataFrame:
    df = data.copy()
    close = df["close"]
    df["ma_fast"] = close.rolling(9).mean()
    df["ma_slow"] = close.rolling(21).mean()
    df["ma_trend"] = (df["ma_fast"] - df["ma_slow"]) / df["ma_slow"]
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - (100 / (1 + gain / (loss + 1e-9)))
    true_range = pd.concat(
        [df["high"] - df["low"], (df["high"] - close.shift()).abs(), (df["low"] - close.shift()).abs()], axis=1
    ).max(axis=1)
    df["atr"] = true_range.rolling(14).mean()
    df["atr_pct"] = df["atr"] / close
    return df


def make_labels(df: pd.DataFrame, horizon: int = HORIZON) -> tuple[np.ndarray, np.ndarray]:
    """1 = long setup worked, 2 = short setup worked, 0 = neither. `known` is False where the
    outcome is not decided yet (the last `horizon` bars) or ATR is missing."""
    high, low, close, atr = (df[c].to_numpy() for c in ("high", "low", "close", "atr"))
    n = len(df)
    labels = np.zeros(n, dtype=int)
    known = np.zeros(n, dtype=bool)
    for i in range(n - horizon):
        a = atr[i]
        if not np.isfinite(a) or a <= 0:
            continue
        known[i] = True
        c = close[i]
        outcome = 0
        for step in range(1, horizon + 1):  # long: +1.5 ATR before -1.0 ATR
            if high[i + step] >= c + 1.5 * a:
                outcome = 1
                break
            if low[i + step] <= c - 1.0 * a:
                break
        if outcome == 0:
            for step in range(1, horizon + 1):  # short: -1.5 ATR before +1.0 ATR
                if low[i + step] <= c - 1.5 * a:
                    outcome = 2
                    break
                if high[i + step] >= c + 1.0 * a:
                    break
        labels[i] = outcome
    return labels, known


def _forest() -> RandomForestClassifier:
    return RandomForestClassifier(n_estimators=100, max_depth=5, random_state=42, n_jobs=1)


def _backtest(X: pd.DataFrame, y: np.ndarray, times: pd.Series) -> dict | None:
    """Train on the older 80% and test the LONG/SHORT calls on the newest 20%."""
    split = int(len(X) * 0.8)
    if split < 200 or len(X) - split < 50:
        return None
    model = _forest().fit(X.iloc[:split], y[:split])
    predicted = model.predict(X.iloc[split:])
    truth = y[split:]
    calls = np.isin(predicted, [1, 2])
    result = {
        "samples": int(len(truth)),
        "days": int((times.iloc[-1] - times.iloc[split]).days),
        "calls": int(calls.sum()),
        "hit_rate": None,
        "chance": round(float((np.mean(truth == 1) + np.mean(truth == 2)) / 2 * 100), 1),
    }
    if calls.any():
        result["hit_rate"] = round(float(np.mean(predicted[calls] == truth[calls]) * 100), 1)
    return result


# ---------------------------------------------------------------- the signal
def _tick(progress, step: int, message: str) -> None:
    if progress:
        try:
            progress(step, STAGES, message)
        except Exception:  # progress reporting must never break the agent
            pass


def generate_signal(raw_symbol: str, interval: str = INTERVAL, days: int = HISTORY_DAYS, progress=None) -> dict:
    """`progress(step, total, message)` is called as each of the 6 stages starts."""
    symbol = normalize_symbol(raw_symbol)
    _tick(progress, 1, f"Fetching {days} days of {symbol} market data")
    df, source = get_history(symbol, interval, days)
    _tick(progress, 2, f"Calculating indicators from {len(df)} candles ({source})")
    df = add_features(df)
    _tick(progress, 3, "Labelling past long and short setups")
    labels, known = make_labels(df)
    usable = known & df[FEATURES].notna().all(axis=1).to_numpy()
    if usable.sum() < 300:
        raise AgentError(f"Not enough history to train on for {symbol}.")
    X = df.loc[usable, FEATURES]
    y = labels[usable]
    _tick(progress, 4, "Backtesting on the most recent data")
    backtest = _backtest(X, y, df.loc[usable, "open_time"])
    _tick(progress, 5, "Training the model")
    model = _forest().fit(X, y)

    _tick(progress, 6, "Reading the latest candle")
    last = df.iloc[[-1]]
    if not last[FEATURES].notna().all(axis=1).iloc[0]:
        raise AgentError(f"The latest {symbol} candle has no indicators yet.")
    probabilities = dict(zip(model.classes_, model.predict_proba(last[FEATURES])[0]))
    p_long, p_short = float(probabilities.get(1, 0.0)), float(probabilities.get(2, 0.0))
    predicted = int(model.predict(last[FEATURES])[0])
    alternative = predicted == 0  # the model sees no clear setup; the stronger side is shown as a weak option
    if predicted == 1 or (alternative and p_long > p_short):
        direction, confidence = "LONG", p_long
    else:
        direction, confidence = "SHORT", p_short

    entry = float(last["close"].iloc[0])
    atr = float(last["atr"].iloc[0])
    sign = 1 if direction == "LONG" else -1
    return {
        "symbol": symbol, "interval": interval, "direction": direction, "alternative": alternative,
        "confidence": round(confidence * 100, 2), "entry": entry,
        "tp": entry + sign * 1.5 * atr, "sl": entry - sign * 1.0 * atr, "atr": atr,
        "source": source, "backtest": backtest,
        "candle_time": last["open_time"].iloc[0].isoformat(), "generated_at": int(time.time()),
    }


if __name__ == "__main__":
    from agent_store import format_text

    raw = sys.argv[1] if len(sys.argv) > 1 else input("Enter a Binance perpetual symbol (e.g. BTC, SOL, ETHUSDT): ")
    print(f"\nRunning the agent on {normalize_symbol(raw)}...")
    try:
        print("\n" + format_text(generate_signal(raw, progress=lambda step, total, message: print(f"[{step}/{total}] {message}..."))))
    except AgentError as exc:
        sys.exit(f"Error: {exc}")
