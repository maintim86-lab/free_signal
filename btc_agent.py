from __future__ import annotations

import threading
import time

import numpy as np
import pandas as pd
import yfinance as yf
from sklearn.ensemble import RandomForestClassifier
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator, MACD, SMAIndicator

FEATURES = [
    "SMA_10",
    "SMA_30",
    "EMA_12",
    "RSI",
    "MACD",
    "MACD_signal",
    "Return",
    "Volatility",
    "Volume",
    "Hour",
]

CACHE_SECONDS = 55 * 60  # the model retrains about once an hour, not on every request
_LOCK = threading.Lock()
_CACHE: dict[float, tuple[float, dict]] = {}

SUGGESTIONS = {
    "LONG": "LOOK FOR LONG / BUY opportunities",
    "SHORT": "LOOK FOR SHORT / SELL opportunities",
    "NEUTRAL": "NO CLEAR EDGE -- Stay neutral",
}


class SignalError(Exception):
    """Raised with a readable message when a signal cannot be produced."""


def compute_btc_1h_signal(confidence_threshold: float = 0.58) -> dict:
    """Train the model and return the signal as a dict (slow: several seconds)."""
    try:
        btc = yf.download("BTC-USD", period="730d", interval="1h", progress=False)
    except Exception as exc:
        raise SignalError("Could not fetch BTC-USD market data right now.") from exc
    if btc is None or btc.empty:
        raise SignalError("Could not fetch BTC-USD market data right now.")
    if isinstance(btc.columns, pd.MultiIndex):
        btc.columns = btc.columns.get_level_values(0)
    btc = btc[["Open", "High", "Low", "Close", "Volume"]].dropna()
    df = btc.copy()
    df["SMA_10"] = SMAIndicator(df["Close"], window=10).sma_indicator()
    df["SMA_30"] = SMAIndicator(df["Close"], window=30).sma_indicator()
    df["EMA_12"] = EMAIndicator(df["Close"], window=12).ema_indicator()
    df["RSI"] = RSIIndicator(df["Close"], window=14).rsi()
    macd = MACD(df["Close"])
    df["MACD"] = macd.macd()
    df["MACD_signal"] = macd.macd_signal()
    df["Return"] = df["Close"].pct_change()
    df["Volatility"] = df["Return"].rolling(window=12).std()
    df["Hour"] = df.index.hour
    next_close = df["Close"].shift(-1)
    df["Target"] = (next_close > df["Close"]).astype(float).where(next_close.notna())
    model_df = df[FEATURES + ["Target"]].dropna()
    latest_row = df[FEATURES].dropna().iloc[[-1]]
    if len(model_df) < 100 or latest_row.empty:
        raise SignalError("Not enough indicator history to generate a signal.")
    X = model_df[FEATURES]
    y = model_df["Target"]
    split = int(len(X) * 0.85)
    X_train, y_train = X.iloc[:split], y.iloc[:split]
    model = RandomForestClassifier(
        n_estimators=300,
        max_depth=10,
        min_samples_leaf=5,
        random_state=42,
        n_jobs=-1,
    )
    model.fit(X_train, y_train)

    # Quick backtest on the newest 15% of hours, which the model never saw during training.
    X_test, y_test = X.iloc[split:], y.iloc[split:].values
    proba = model.predict_proba(X_test)
    test_pred = model.classes_[proba.argmax(axis=1)]
    test_conf = proba.max(axis=1)
    backtest = {
        "days": int((X_test.index[-1] - X_test.index[0]).days),
        "samples": int(len(y_test)),
        "accuracy": round(float((test_pred == y_test).mean() * 100), 1),
        "up_rate": round(float(y_test.mean() * 100), 1),
        "signals": 0,
        "hit_rate": None,
        "avg_return": None,
    }
    confident = test_conf >= confidence_threshold
    if confident.any():
        next_return = (next_close / df["Close"] - 1).loc[X_test.index].values[confident]
        trade_return = np.where(test_pred[confident] == 1, next_return, -next_return)
        backtest.update(
            signals=int(confident.sum()),
            hit_rate=round(float((test_pred[confident] == y_test[confident]).mean() * 100), 1),
            avg_return=round(float(trade_return.mean() * 100), 3),  # % per trade, before fees
        )
    prediction = int(model.predict(latest_row)[0])
    probabilities = model.predict_proba(latest_row)[0]
    current_price = float(df["Close"].dropna().iloc[-1])
    confidence = float(np.max(probabilities)) * 100.0
    has_edge = confidence >= confidence_threshold * 100
    if prediction == 1 and has_edge:
        side = "LONG"
    elif prediction == 0 and has_edge:
        side = "SHORT"
    else:
        side = "NEUTRAL"
    return {
        "price": current_price,
        "direction": "UP" if prediction == 1 else "DOWN",
        "confidence": round(confidence, 1),
        "side": side,
        "backtest": backtest,
        "generated_at": int(time.time()),
    }


def get_btc_1h_signal_data(confidence_threshold: float = 0.58, max_age: float = CACHE_SECONDS) -> dict:
    """Cached signal. Pass max_age=0 to force a fresh run. Raises SignalError."""
    with _LOCK:
        hit = _CACHE.get(confidence_threshold)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        data = compute_btc_1h_signal(confidence_threshold)
        _CACHE[confidence_threshold] = (time.time(), data)
        return data


def format_signal(signal: dict) -> str:
    direction = "UP [^]" if signal["direction"] == "UP" else "DOWN [v]"
    lines = [
        "BTC 1-HOUR PREDICTION AGENT",
        f"Current Price     : ${signal['price']:,.2f}",
        f"Next 1H Prediction: {direction}",
        f"Confidence        : {signal['confidence']:.1f}%",
        f"Agent Suggestion  : {SUGGESTIONS[signal['side']]}",
    ]
    bt = signal.get("backtest")
    if bt:
        if bt["signals"]:
            lines.append(
                f"Backtest ({bt['days']}d)    : {bt['hit_rate']:.1f}% right on {bt['signals']} confident "
                f"signals, avg {bt['avg_return']:+.3f}% per trade before fees"
            )
        else:
            lines.append(f"Backtest ({bt['days']}d)    : no confident signals in the test period")
        lines.append(f"Overall accuracy  : {bt['accuracy']:.1f}% ({bt['up_rate']:.1f}% of hours were up)")
    lines.append("Note: Model output is for informational analysis, not financial advice.")
    return "\n".join(lines)


def get_btc_1h_signal(confidence_threshold: float = 0.58) -> str:
    """Same text output as before; used by the Telegram bot."""
    try:
        return format_signal(get_btc_1h_signal_data(confidence_threshold))
    except SignalError as exc:
        return str(exc)
        
