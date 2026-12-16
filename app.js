const products = {
  BTC: { pair: 'BTC-USD', name: 'Bitcoin' },
  ETH: { pair: 'ETH-USD', name: 'Ethereum' },
  SOL: { pair: 'SOL-USD', name: 'Solana' },
};

const connectionEl = document.querySelector('#connection');
const connectionLabel = document.querySelector('#connection-label');
const updatedAtEl = document.querySelector('#updated-at');
const excludedBases = new Set([
  'BUSD', 'DAI', 'FDUSD', 'TUSD', 'USDC', 'USDE', 'USDP', 'USDS', 'USDT', 'USTC',
]);
const retryBaseMs = 1000;
const retryMaxMs = 30000;
const gainerPairLimit = 100;
let socket;
let retryCount = 0;
let reconnectTimer;
let hasGainerData = false;

function setConnection(state, label) {
  connectionEl.dataset.state = state;
  connectionLabel.textContent = label;
}

function setPrice(symbol, price, open24h, timestamp = new Date()) {
  if (!Number.isFinite(price) || price <= 0) return;

  const priceEl = document.querySelector(`#price-${symbol}`);
  const changeEl = document.querySelector(`#change-${symbol}`);
  const timeEl = document.querySelector(`#time-${symbol}`);
  const decimals = price < 1 ? 4 : 2;

  priceEl.textContent = new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: decimals,
  }).format(price);

  if (Number.isFinite(open24h) && open24h > 0) {
    const change = ((price - open24h) / open24h) * 100;
    const direction = change > 0 ? 'up' : change < 0 ? 'down' : 'flat';
    changeEl.dataset.direction = direction;
    changeEl.textContent = `${change > 0 ? '+' : ''}${change.toFixed(2)}%`;
  }

  const time = new Intl.DateTimeFormat('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  }).format(timestamp);
  timeEl.textContent = `Updated ${time}`;
  if (Number.isFinite(open24h) && open24h > 0) {
    updatedAtEl.textContent = `Last tick ${time}`;
  }
}

async function fetchJson(url, timeoutMs = 15000) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
      signal: controller.signal,
    });
    if (!response.ok) throw new Error(`Request failed (${response.status}): ${url}`);
    return await response.json();
  } finally {
    clearTimeout(timeout);
  }
}

async function loadOpeningPrices() {
  await Promise.all(Object.entries(products).map(async ([symbol, product]) => {
    try {
      const result = await fetchJson(`https://api.coinbase.com/v2/prices/${product.pair}/spot`);
      setPrice(symbol, Number(result.data?.amount), NaN);
      document.querySelector(`#time-${symbol}`).textContent = 'Waiting for live ticker';
    } catch (error) {
      console.warn(`Could not load opening price for ${symbol}:`, error);
    }
  }));
}

async function loadAltcoinIndex() {
  const detail = document.querySelector('#altcoin-detail');
  try {
    const result = await fetchJson('https://api.coingecko.com/api/v3/global');
    const global = result.data;
    const totalMarketCap = Number(global?.total_market_cap?.usd);
    const bitcoinDominance = Number(global?.market_cap_percentage?.btc);
    if (!Number.isFinite(totalMarketCap) || totalMarketCap < 0
      || !Number.isFinite(bitcoinDominance) || bitcoinDominance < 0 || bitcoinDominance > 100) {
      throw new Error('CoinGecko response did not include global market-cap data.');
    }

    const altcoinMarketCap = totalMarketCap * (1 - bitcoinDominance / 100);
    document.querySelector('#altcoin-value').textContent = new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      notation: 'compact',
      maximumFractionDigits: 2,
    }).format(altcoinMarketCap);
    detail.textContent = `Excluding Bitcoin · BTC dominance ${bitcoinDominance.toFixed(1)}%`;
    document.querySelector('#altcoin-updated').textContent = `Updated ${formatUtcMinusFiveTime()}`;
  } catch (error) {
    console.warn('Could not load altcoin market-cap index:', error);
    if (document.querySelector('#altcoin-value').textContent === '--') {
      detail.textContent = 'Index unavailable · retrying';
    } else {
      detail.textContent = 'Refresh failed · showing last value';
    }
  }
}

function formatUtcMinusFiveTime(date = new Date()) {
  const time = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Bogota',
    hour: 'numeric',
    minute: '2-digit',
  }).format(date);
  return `${time} UTC-5`;
}

function eligibleUsdtTicker(ticker) {
  if (typeof ticker.symbol !== 'string' || !ticker.symbol.endsWith('USDT')) return false;
  const base = ticker.symbol.slice(0, -4);
  return Number(ticker.quoteVolume) > 0
    && Number(ticker.lastPrice) > 0
    && !excludedBases.has(base)
    && !/(UP|DOWN|BULL|BEAR)$/.test(base);
}

async function mapWithConcurrency(items, concurrency, callback) {
  const results = new Array(items.length);
  let nextIndex = 0;
  const workers = Array.from({ length: Math.min(concurrency, items.length) }, async () => {
    while (nextIndex < items.length) {
      const index = nextIndex;
      nextIndex += 1;
      results[index] = await callback(items[index]);
    }
  });
  await Promise.all(workers);
  return results;
}

async function getDailyOpen(candidate) {
  const baseUrl = candidate.market === 'Spot'
    ? 'https://api.binance.com/api/v3/klines'
    : 'https://fapi.binance.com/fapi/v1/klines';
  const params = new URLSearchParams({
    symbol: candidate.symbol,
    interval: '1d',
    timeZone: '-05:00',
    limit: '1',
  });
  const candles = await fetchJson(`${baseUrl}?${params}`, 12000);
  const open = Number(candles?.[0]?.[1]);
  const current = Number(candidate.lastPrice);
  if (!Number.isFinite(open) || open <= 0 || !Number.isFinite(current) || current <= 0) {
    return null;
  }
  return {
    ...candidate,
    change: ((current - open) / open) * 100,
  };
}

async function loadBinanceTopGainer() {
  const status = document.querySelector('#gainer-updated');
  try {
    const [spotTickers, perpetualTickers, futuresInfo] = await Promise.all([
      fetchJson('https://api.binance.com/api/v3/ticker/24hr'),
      fetchJson('https://fapi.binance.com/fapi/v1/ticker/24hr'),
      fetchJson('https://fapi.binance.com/fapi/v1/exchangeInfo'),
    ]);
    if (!Array.isArray(spotTickers) || !Array.isArray(perpetualTickers)) {
      throw new Error('Binance did not return ticker lists.');
    }

    const perpetualSymbols = new Set(
      futuresInfo.symbols
        .filter((item) => item.contractType === 'PERPETUAL'
          && item.quoteAsset === 'USDT'
          && item.status === 'TRADING')
        .map((item) => item.symbol),
    );
    const candidates = [
      ...spotTickers
        .filter(eligibleUsdtTicker)
        .map((ticker) => ({ ...ticker, market: 'Spot' })),
      ...perpetualTickers
        .filter((ticker) => eligibleUsdtTicker(ticker) && perpetualSymbols.has(ticker.symbol))
        .map((ticker) => ({ ...ticker, market: 'Perpetual' })),
    ]
      .sort((left, right) => Number(right.quoteVolume) - Number(left.quoteVolume))
      .slice(0, gainerPairLimit);

    if (!candidates.length) throw new Error('No eligible Binance USDT pairs were returned.');

    let failedCandles = 0;
    const ranked = await mapWithConcurrency(candidates, 10, async (candidate) => {
      try {
        return await getDailyOpen(candidate);
      } catch (error) {
        failedCandles += 1;
        if (failedCandles <= 3) {
          console.warn(`Could not load ${candidate.market} daily candle for ${candidate.symbol}:`, error);
        }
        return null;
      }
    });
    const results = ranked.filter(Boolean).sort((left, right) => right.change - left.change);
    if (!results.length) throw new Error('No daily candles were available for the selected pairs.');
    renderMovers(results);

    const winner = results[0];
    const symbol = winner.symbol.slice(0, -4);
    document.querySelector('#gainer-symbol').textContent = winner.change > 0
      ? symbol
      : 'No positive gainer';
    const changeEl = document.querySelector('#gainer-change');
    changeEl.textContent = winner.change > 0 ? `+${winner.change.toFixed(2)}%` : '--';
    changeEl.dataset.direction = winner.change > 0 ? 'up' : 'flat';
    document.querySelector('#gainer-market').textContent = winner.change > 0
      ? `${winner.market} · ${winner.symbol}`
      : `Best return ${winner.change.toFixed(2)}% · ${winner.market} · ${winner.symbol}`;
    const failures = failedCandles ? ` · ${failedCandles} candles unavailable` : '';
    hasGainerData = true;
    status.textContent = `Updated ${formatUtcMinusFiveTime()} · Top ${candidates.length} by volume · ${results.length} ranked${failures}`;
  } catch (error) {
    console.warn('Could not load Binance top gainer:', error);
    status.textContent = hasGainerData
      ? 'Refresh failed · showing last result'
      : 'Binance data unavailable · retrying';
  }
}

function renderMovers(results) {
  const seen = new Set();
  const unique = results.filter((r) => !seen.has(r.symbol) && seen.add(r.symbol));
  const fill = (selector, rows) => {
    rows = rows.length ? rows : [null];
    document.querySelector(selector).replaceChildren(...rows.map((r) => {
      const li = document.createElement('li');
      if (!r) { li.className = 'muted'; li.textContent = 'None right now'; return li; }
      const name = document.createElement('span');
      name.textContent = r.symbol.slice(0, -4);
      const pct = document.createElement('span');
      pct.dataset.direction = r.change > 0 ? 'up' : 'down';
      pct.textContent = `${r.change > 0 ? '+' : ''}${r.change.toFixed(2)}%`;
      li.append(name, pct);
      return li;
    }));
  };
  fill('#gainers-list', unique.filter((r) => r.change > 0).slice(0, 10));
  fill('#losers-list', unique.filter((r) => r.change < 0).slice(-10).reverse());
}

function connect() {
  setConnection('connecting', retryCount === 0 ? 'Connecting to market' : 'Reconnecting');
  socket = new WebSocket('wss://ws-feed.exchange.coinbase.com');

  socket.addEventListener('open', () => {
    setConnection('connecting', 'Connected · waiting for ticker');
    socket.send(JSON.stringify({
      type: 'subscribe',
      product_ids: Object.values(products).map((product) => product.pair),
      channels: ['ticker', 'heartbeat'],
    }));
  });

  socket.addEventListener('message', (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch (error) {
      console.warn('Received an unreadable market update:', error);
      return;
    }

    if (message.type === 'heartbeat') {
      retryCount = 0;
      setConnection('live', 'Live market feed');
      return;
    }
    if (message.type !== 'ticker') return;

    const entry = Object.entries(products).find(([, product]) => product.pair === message.product_id);
    if (!entry) return;

    retryCount = 0;
    const [symbol] = entry;
    setPrice(symbol, Number(message.price), Number(message.open_24h), new Date(message.time));
    setConnection('live', 'Live market feed');
  });

  socket.addEventListener('error', () => {
    setConnection('offline', 'Market feed unavailable');
    socket.close();
  });

  socket.addEventListener('close', () => {
    setConnection('offline', 'Reconnecting to market');
    const delay = Math.min(retryBaseMs * (2 ** retryCount), retryMaxMs);
    retryCount += 1;
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connect, delay);
  });
}

loadOpeningPrices();
loadAltcoinIndex();
loadBinanceTopGainer();
connect();
setInterval(loadAltcoinIndex, 60_000);
setInterval(loadBinanceTopGainer, 5 * 60_000);

const postFeed = document.querySelector('#post-feed');
let allPosts = [];
let activeKind = 'all';

function renderFeed() {
  const rows = allPosts.filter((p) => activeKind === 'all' || p.kind === activeKind);
  postFeed.replaceChildren(...(rows.length ? rows.map((p) => renderPost(p)) : [el('p', 'muted', 'No posts yet.')]));
}

async function loadPosts() {
  try {
    const data = await fetchJson(`data/posts.json?t=${Date.now()}`);
    allPosts = Array.isArray(data) ? data : data.posts || [];
    document.querySelector('.feed-section').hidden = !allPosts.length;
    renderFeed();
  } catch (error) {
    console.warn('Could not load posts:', error);
    document.querySelector('.feed-section').hidden = true; // no posts server: hide the section
  }
}

document.querySelectorAll('.tab').forEach((tab) => tab.addEventListener('click', () => {
  activeKind = tab.dataset.kind;
  document.querySelectorAll('.tab').forEach((t) => t.setAttribute('aria-pressed', String(t === tab)));
  renderFeed();
}));

loadPosts();
setInterval(loadPosts, 60_000);

const PAYMENT_NETWORK = ''; // e.g. 'BNB Smart Chain (BEP20)': set the network buyers must pay on
if (PAYMENT_NETWORK) {
  const note = document.querySelector('#pay-network');
  note.textContent = `Network: ${PAYMENT_NETWORK}`;
  note.hidden = false;
}

document.querySelector('#copy-address').addEventListener('click', async (event) => {
  const button = event.currentTarget;
  const target = document.querySelector('#pay-address');
  try {
    await navigator.clipboard.writeText(target.textContent.trim());
    button.textContent = 'Copied ✓';
  } catch (error) {
    const range = document.createRange();
    range.selectNodeContents(target);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
    button.textContent = 'Press and hold to copy';
  }
  setTimeout(() => { button.textContent = 'Copy address'; }, 2500);
});

const BTC_ADVICE = {
  LONG: 'Look for long / buy opportunities',
  SHORT: 'Look for short / sell opportunities',
  NEUTRAL: 'No clear edge: stay neutral',
};

async function loadBtcSignal() {
  const status = document.querySelector('#btc-status');
  const body = document.querySelector('#btc-body');
  const stamp = document.querySelector('#btc-updated');
  try {
    const { signal, updated, error, enabled } = await fetchJson('/api/btc');
    document.querySelector('.btc-signal').hidden = false;
    if (!signal) {
      body.hidden = true;
      status.hidden = false;
      status.textContent = enabled
        ? (error || 'Preparing the first signal. This can take a minute.')
        : (error || 'The BTC signal agent is not running on this server.');
      stamp.textContent = 'Waiting for the agent';
      return;
    }
    status.hidden = true;
    body.hidden = false;
    const side = document.querySelector('#btc-side');
    side.textContent = signal.side;
    side.dataset.side = signal.side;
    document.querySelector('#btc-price').textContent =
      `$${signal.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    document.querySelector('#btc-direction').textContent = signal.direction === 'UP' ? 'Up ▲' : 'Down ▼';
    document.querySelector('#btc-confidence').textContent = `${signal.confidence.toFixed(1)}%`;
    document.querySelector('#btc-advice').textContent = BTC_ADVICE[signal.side] || '-';
    document.querySelector('#btc-conf-fill').style.width = `${Math.min(100, signal.confidence)}%`;
    const bt = signal.backtest;
    const btNote = document.querySelector('#btc-backtest');
    btNote.hidden = !bt;
    if (bt) {
      btNote.textContent = bt.signals
        ? `Backtest on the last ${bt.days} days the model never trained on: ${bt.hit_rate.toFixed(1)}% right across ${bt.signals} confident signals, average ${bt.avg_return >= 0 ? '+' : ''}${bt.avg_return.toFixed(3)}% per trade before fees. Overall accuracy ${bt.accuracy.toFixed(1)}% (${bt.up_rate.toFixed(1)}% of hours were up).`
        : `Backtest on the last ${bt.days} days: no confident signals. Overall accuracy ${bt.accuracy.toFixed(1)}%.`;
    }
    const ageMinutes = Math.round((Date.now() / 1000 - updated) / 60);
    stamp.textContent = ageMinutes > 150
      ? `Updated ${ageMinutes} min ago, may be outdated`
      : `Updated ${new Date(updated * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
  } catch (error) {
    body.hidden = true;
    status.hidden = false;
    document.querySelector('.btc-signal').hidden = true; // no signal server: hide the section
  }
}

loadBtcSignal();
setInterval(loadBtcSignal, 5 * 60_000);

const altSymbols = ['BNB', 'XRP', 'ADA', 'DOGE', 'TRX', 'AVAX', 'LINK', 'DOT', 'LTC', 'NEAR', 'SHIB', 'UNI'];
const altCards = new Map();
const altUpdated = document.querySelector('#alts-updated');
let altSocket;
let altRetry = 0;
let altHasData = false;

altSymbols.forEach((symbol) => {
  const card = el('article', 'alt-card');
  const head = el('div', 'alt-head');
  head.append(coinLogo({ coin: symbol }), el('strong', null, symbol));
  const price = el('p', 'alt-price', '--');
  const change = el('span', 'alt-change', '--');
  card.append(head, price, change);
  document.querySelector('#alt-grid').append(card);
  altCards.set(symbol, { card, price, change, last: NaN, timer: 0 });
});

function setAltPrice(symbol, price, open) {
  const item = altCards.get(symbol);
  if (!item || !(price > 0)) return;
  altHasData = true;
  const decimals = price >= 1 ? 2 : price >= 0.01 ? 4 : 8;
  item.price.textContent = `$${price.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: decimals })}`;
  if (open > 0) {
    const change = ((price - open) / open) * 100;
    item.change.dataset.direction = change > 0 ? 'up' : change < 0 ? 'down' : 'flat';
    item.change.textContent = `${change > 0 ? '+' : ''}${change.toFixed(2)}%`;
  }
  if (Number.isFinite(item.last) && price !== item.last) {
    item.card.dataset.tick = price > item.last ? 'up' : 'down';
    clearTimeout(item.timer);
    item.timer = setTimeout(() => { delete item.card.dataset.tick; }, 600);
  }
  item.last = price;
}

const clockTime = () => new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

async function loadAltSnapshot() {
  const pairs = encodeURIComponent(JSON.stringify(altSymbols.map((symbol) => `${symbol}USDT`)));
  const rows = await fetchJson(`https://api.binance.com/api/v3/ticker/24hr?symbols=${pairs}`);
  rows.forEach((row) => setAltPrice(row.symbol.slice(0, -4), Number(row.lastPrice), Number(row.openPrice)));
  altUpdated.textContent = `Updated ${clockTime()}`;
}

function connectAlts() {
  const streams = altSymbols.map((symbol) => `${symbol.toLowerCase()}usdt@miniTicker`).join('/');
  altSocket = new WebSocket(`wss://stream.binance.com:9443/stream?streams=${streams}`);
  altSocket.addEventListener('open', () => { altRetry = 0; });
  altSocket.addEventListener('message', (event) => {
    try {
      const tick = JSON.parse(event.data).data;
      setAltPrice(tick.s.slice(0, -4), Number(tick.c), Number(tick.o));
      altUpdated.textContent = `Live · ${clockTime()}`;
    } catch (error) { /* ignore malformed ticks */ }
  });
  altSocket.addEventListener('close', () => {
    if (!altHasData && altRetry >= 3) {
      document.querySelector('.alts').hidden = true; // Binance is unreachable from here
      return;
    }
    altUpdated.textContent = 'Reconnecting…';
    setTimeout(connectAlts, Math.min(30000, 1000 * 2 ** altRetry++));
  });
}

loadAltSnapshot().catch((error) => console.warn('Could not load altcoin prices:', error));
connectAlts();

const premiumButton = document.querySelector('.premium-btn');
if (premiumButton) {
  premiumButton.addEventListener('click', () => {
    const address = document.querySelector('#pay-address');
    address.classList.remove('flash');
    void address.offsetWidth;
    address.classList.add('flash');
  });
    }
    
