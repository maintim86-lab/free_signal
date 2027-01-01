// Market data, indicators and the technical summary used by the signal detail screen and the demo trades.
const Market = (() => {
  const BINANCE = 'https://api.binance.com/api/v3';
  const MEXC = 'https://api.mexc.com/api/v3';
  const BYBIT = 'https://api.bybit.com/v5/market';
  const GATE = 'https://api.gateio.ws/api/v4/spot';
  const COINBASE = 'https://api.exchange.coinbase.com';
  const GRANULARITY = { '1m': 60, '5m': 300, '15m': 900, '1h': 3600, '4h': 21600, '1d': 86400 }; // Coinbase has no 4h: 6h is used
  const TIMEFRAMES = Object.keys(GRANULARITY);
  const BYBIT_TF = { '1m': '1', '5m': '5', '15m': '15', '1h': '60', '4h': '240', '1d': 'D' };
  const SOURCES = ['binance', 'bybit', 'gate', 'mexc', 'coinbase'];
  const NAMES = { binance: 'Binance', bybit: 'Bybit', gate: 'Gate.io', mexc: 'MEXC', coinbase: 'Coinbase' };
  const worked = {}; // pair -> the source that answered last time, tried first next time

  const normalizeTf = (value) => { const tf = String(value || '').trim().toLowerCase(); return TIMEFRAMES.includes(tf) ? tf : '15m'; };

  // "SOL/USDT", "SOLUSDT", "sol" -> { base: 'SOL', quote: 'USDT' }; null when it does not look like a crypto pair.
  function parsePair(source) {
    const raw = String(source.pair || source.coin || '').toUpperCase().replace(/\s/g, '');
    if (!raw) return null;
    let base = raw;
    let quote = 'USDT';
    if (/[/-]/.test(raw)) [base, quote] = raw.split(/[/-]/);
    else { const m = raw.match(/^(.{2,})(USDT|USDC|BUSD)$/); if (m) { base = m[1]; quote = m[2]; } }
    return /^[A-Z0-9]{2,10}$/.test(base) && /^[A-Z]{3,4}$/.test(quote || 'USDT') ? { base, quote: quote || 'USDT' } : null;
  }

  // Every request has a time limit, so one stalled connection can never freeze the live updates.
  async function getJson(url, ms = 7000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), ms);
    try {
      const response = await fetch(url, { signal: controller.signal });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return await response.json();
    } finally { clearTimeout(timer); }
  }

  const binanceRow = (r) => ({ time: Math.floor(r[0] / 1000), open: +r[1], high: +r[2], low: +r[3], close: +r[4], volume: +r[5] });

  const adapters = {
    binance: {
      price: async (p) => +(await getJson(`${BINANCE}/ticker/price?symbol=${p.base}${p.quote}`)).price,
      candles: async (p, tf, n) => (await getJson(`${BINANCE}/klines?symbol=${p.base}${p.quote}&interval=${tf}&limit=${n}`)).map(binanceRow),
    },
    mexc: {
      price: async (p) => +(await getJson(`${MEXC}/ticker/price?symbol=${p.base}${p.quote}`)).price,
      candles: async (p, tf, n) => (await getJson(`${MEXC}/klines?symbol=${p.base}${p.quote}&interval=${tf === '1h' ? '60m' : tf}&limit=${n}`)).map(binanceRow),
    },
    bybit: {
      price: async (p) => +(await getJson(`${BYBIT}/tickers?category=spot&symbol=${p.base}${p.quote}`)).result.list[0].lastPrice,
      candles: async (p, tf, n) => (await getJson(`${BYBIT}/kline?category=spot&symbol=${p.base}${p.quote}&interval=${BYBIT_TF[tf]}&limit=${n}`))
        .result.list.map(binanceRow).sort((a, b) => a.time - b.time),
    },
    gate: {
      price: async (p) => +(await getJson(`${GATE}/tickers?currency_pair=${p.base}_${p.quote}`))[0].last,
      // [time, quote volume, close, high, low, open, base volume]
      candles: async (p, tf, n) => (await getJson(`${GATE}/candlesticks?currency_pair=${p.base}_${p.quote}&interval=${tf}&limit=${n}`))
        .map((r) => ({ time: +r[0], close: +r[2], high: +r[3], low: +r[4], open: +r[5], volume: +r[6] })),
    },
    coinbase: {
      price: async (p) => +(await getJson(`${COINBASE}/products/${p.base}-USD/ticker`)).price,
      candles: async (p, tf) => (await getJson(`${COINBASE}/products/${p.base}-USD/candles?granularity=${GRANULARITY[tf]}`))
        .map((r) => ({ time: r[0], low: r[1], high: r[2], open: r[3], close: r[4], volume: r[5] })).sort((a, b) => a.time - b.time),
    },
  };

  // Ask the source that worked last time first, then the others at the same time; the first good answer wins.
  async function ask(kind, pair, valid, ...args) {
    const key = `${pair.base}${pair.quote}`;
    const attempt = async (name) => {
      const value = await adapters[name][kind](pair, ...args);
      if (!valid(value)) throw new Error('empty');
      worked[key] = name;
      return value;
    };
    const first = worked[key];
    if (first) { try { return await attempt(first); } catch (error) { /* fall through to the others */ } }
    const rest = SOURCES.filter((name) => name !== first);
    try { return await Promise.any(rest.map(attempt)); } catch (error) {
      throw new Error(`No live ${kind === 'price' ? 'price' : 'chart data'} for ${pair.base}/${pair.quote} (tried ${SOURCES.map((n) => NAMES[n]).join(', ')}).`);
    }
  }

  const candles = (pair, timeframe = '15m', limit = 500) => ask('candles', pair, (rows) => Array.isArray(rows) && rows.length > 0, normalizeTf(timeframe), limit);
  const price = (pair) => ask('price', pair, (value) => Number.isFinite(value) && value > 0);
  const sourceFor = (pair) => NAMES[worked[`${pair.base}${pair.quote}`]] || '';

  // ---- indicators (arrays line up with the candles; null while there is not enough history)
  function ema(values, period) {
    const k = 2 / (period + 1);
    let prev;
    return values.map((v, i) => { prev = i === 0 ? v : v * k + prev * (1 - k); return i >= period - 1 ? prev : null; });
  }

  const strength = (gain, loss) => (gain === 0 && loss === 0 ? 50 : 100 - 100 / (1 + gain / (loss || 1e-9))); // a flat market is neutral

  function rsi(closes, period = 14) {
    const out = new Array(closes.length).fill(null);
    let gain = 0;
    let loss = 0;
    for (let i = 1; i < closes.length; i++) {
      const change = closes[i] - closes[i - 1];
      const g = Math.max(change, 0);
      const l = Math.max(-change, 0);
      if (i <= period) {
        gain += g; loss += l;
        if (i === period) { gain /= period; loss /= period; out[i] = strength(gain, loss); }
      } else {
        gain = (gain * (period - 1) + g) / period;
        loss = (loss * (period - 1) + l) / period;
        out[i] = strength(gain, loss);
      }
    }
    return out;
  }

  function macd(closes) {
    const fast = ema(closes, 12);
    const slow = ema(closes, 26);
    const line = closes.map((_, i) => (fast[i] != null && slow[i] != null ? fast[i] - slow[i] : null));
    const start = line.findIndex((v) => v != null);
    const part = start < 0 ? [] : ema(line.slice(start), 9);
    const signal = line.map((_, i) => (start >= 0 && i >= start ? part[i - start] : null));
    const hist = line.map((v, i) => (v != null && signal[i] != null ? v - signal[i] : null));
    return { line, signal, hist };
  }

  // Nearest swing-based support below and resistance above the price (levels within 0.3% are merged).
  function levels(candles, last) {
    const rows = candles.slice(-250);
    const w = 5;
    const swings = [];
    for (let i = w; i < rows.length - w; i++) {
      const slice = rows.slice(i - w, i + w + 1);
      if (slice.every((c) => c.high <= rows[i].high)) swings.push(rows[i].high);
      if (slice.every((c) => c.low >= rows[i].low)) swings.push(rows[i].low);
    }
    const merged = [];
    swings.sort((a, b) => a - b).forEach((v) => {
      const top = merged[merged.length - 1];
      if (top && Math.abs(v - top.p) / top.p < 0.003) { top.p = (top.p * top.n + v) / (top.n + 1); top.n += 1; } else merged.push({ p: v, n: 1 });
    });
    return {
      support: merged.filter((x) => x.p < last).sort((a, b) => b.p - a.p).slice(0, 2).map((x) => x.p),
      resistance: merged.filter((x) => x.p > last).sort((a, b) => a.p - b.p).slice(0, 2).map((x) => x.p),
    };
  }

  const fmt = (value) => { const n = Number(value); return n.toFixed(n >= 1000 ? 1 : n >= 1 ? 3 : n >= 0.01 ? 5 : 8); };

  function summarize(rows, signal = {}) {
    const closes = rows.map((c) => c.close);
    const last = closes[closes.length - 1];
    const at = (arr, back = 0) => arr[arr.length - 1 - back];
    const e20 = at(ema(closes, 20));
    const e50 = at(ema(closes, 50));
    const e200 = at(ema(closes, 200));
    const rsiNow = at(rsi(closes));
    const m = macd(closes);
    const h = at(m.hist);
    const hp = at(m.hist, 1);

    let trend = 'Sideways';
    if (e20 != null && e50 != null) {
      if (e20 > e50 && last > e50) trend = 'Bullish';
      else if (e20 < e50 && last < e50) trend = 'Bearish';
    }
    const rsiState = rsiNow == null ? 'Neutral' : rsiNow >= 70 ? 'Overbought' : rsiNow <= 30 ? 'Oversold' : 'Neutral';
    const growing = h != null && hp != null && Math.abs(h) > Math.abs(hp) && Math.sign(h) === Math.sign(hp);
    const momentum = growing ? 'Strong' : 'Weak';
    const score = (trend === 'Bullish' ? 1 : trend === 'Bearish' ? -1 : 0)
      + (rsiState === 'Oversold' ? 1 : rsiState === 'Overbought' ? -1 : 0)
      + (h > 0 ? 1 : h < 0 ? -1 : 0)
      + (e200 != null ? (last > e200 ? 1 : -1) : 0);
    const bias = score >= 2 ? 'BUY' : score <= -2 ? 'SELL' : 'WAIT';
    const wanted = signal.direction === 'long' ? 'BUY' : signal.direction === 'short' ? 'SELL' : null;
    const sr = levels(rows, last);
    return {
      price: last, trend, rsi: rsiNow, rsiState, momentum, macdHist: h, bias, score, support: sr.support, resistance: sr.resistance,
      matchesSignal: wanted ? (bias === wanted ? 'Agrees with this signal' : bias === 'WAIT' ? 'No clear confirmation yet' : 'Conflicts with this signal') : null,
      notes: {
        trend: e20 == null || e50 == null ? 'Not enough candles for EMA 20 and EMA 50.'
          : `EMA 20 is ${e20 > e50 ? 'above' : 'below'} EMA 50 and price is ${last > e50 ? 'above' : 'below'} EMA 50${e200 != null ? `; price is ${last > e200 ? 'above' : 'below'} EMA 200` : ''}.`,
        rsi: rsiNow == null ? 'Not enough candles for RSI.' : `RSI 14 is ${rsiNow.toFixed(1)}. Above 70 is overbought, below 30 is oversold.`,
        momentum: h == null ? 'Not enough candles for MACD.' : `MACD histogram is ${h > 0 ? 'positive' : 'negative'} and ${growing ? 'getting stronger' : 'fading or flat'}.`,
      },
    };
  }

  return { parsePair, normalizeTf, candles, price, sourceFor, ema, rsi, macd, levels, summarize, fmt };
})();
