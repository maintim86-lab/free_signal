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
def get_btc_1h_signal(confidence_threshold: float = 0.58) -> str:
btc = yf.download("BTC-USD", period="730d", interval="1h", progress=False)
if btc is None or btc.empty:
return "Could not fetch BTC-USD market data right now."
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
df["Target"] = (df["Close"].shift(-1) > df["Close"]).astype(int)
model_df = df[FEATURES + ["Target"]].dropna()
latest_row = df[FEATURES].dropna().iloc[[-1]]
if len(model_df) < 100 or latest_row.empty:
return "Not enough indicator history to generate a signal."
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
prediction = int(model.predict(latest_row)[0])
probabilities = model.predict_proba(latest_row)[0]
current_price = float(df["Close"].dropna().iloc[-1])
confidence = float(np.max(probabilities)) * 100.0
direction = "UP [^]" if prediction == 1 else "DOWN [v]"
if prediction == 1 and confidence >= confidence_threshold * 100:
suggestion = "LOOK FOR LONG / BUY opportunities"
elif prediction == 0 and confidence >= confidence_threshold * 100:
suggestion = "LOOK FOR SHORT / SELL opportunities"
else:
suggestion = "NO CLEAR EDGE -- Stay neutral"
return (
"BTC 1-HOUR PREDICTION AGENT\n"
f"Current Price     : ${current_price:,.2f}\n"
f"Next 1H Prediction: {direction}\n"
f"Confidence        : {confidence:.1f}%\n"
f"Agent Suggestion  : {suggestion}\n"
"Note: Model output is for informational analysis, not financial advice."
)
