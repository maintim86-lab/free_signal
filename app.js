const products = {
  BTC: { pair: 'BTC-USD', name: 'Bitcoin' },
  ETH: { pair: 'ETH-USD', name: 'Ethereum' },
  SOL: { pair: 'SOL-USD', name: 'Solana' },
};

const connectionEl = document.querySelector('#connection');
const connectionLabel = document.querySelector('#connection-label');
const updatedAtEl = document.querySelector('#updated-at');
const retryBaseMs = 1000;
const retryMaxMs = 30000;
let socket;
let retryCount = 0;
let reconnectTimer;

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
  updatedAtEl.textContent = `Last tick ${time}`;
}

async function loadOpeningPrices() {
  await Promise.all(Object.entries(products).map(async ([symbol, product]) => {
    try {
      const response = await fetch(
        `https://api.coinbase.com/v2/prices/${product.pair}/spot`,
        { headers: { Accept: 'application/json' }, cache: 'no-store' },
      );
      if (!response.ok) throw new Error(`Price request failed (${response.status})`);
      const result = await response.json();
      const price = Number(result.data?.amount);
      setPrice(symbol, price, NaN);
      document.querySelector(`#time-${symbol}`).textContent = 'Waiting for live ticker';
    } catch (error) {
      console.warn(`Could not load opening price for ${symbol}:`, error);
    }
  }));
}

function connect() {
  setConnection('connecting', retryCount === 0 ? 'Connecting to market' : 'Reconnecting');
  socket = new WebSocket('wss://ws-feed.exchange.coinbase.com');

  socket.addEventListener('open', () => {
    retryCount = 0;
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
      setConnection('live', 'Live market feed');
      return;
    }
    if (message.type !== 'ticker') return;

    const entry = Object.entries(products).find(([, product]) => product.pair === message.product_id);
    if (!entry) return;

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
connect();
