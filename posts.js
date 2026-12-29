const KIND_LABEL = { signal: 'Signal', blog: 'Blog', update: 'Update' };
const SIDE = {
  long: { emoji: '🟢', arrow: '▲', label: 'BUY' },
  short: { emoji: '🔴', arrow: '▼', label: 'SELL' },
};
const COIN_CACHE = new Map();
const compactUsd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', notation: 'compact', maximumFractionDigits: 2 });

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

const toNumber = (value) => parseFloat(String(value == null ? '' : value).replace(/[$,\s%]/g, ''));
const withPercent = (value) => {
  const text = String(value == null ? '' : value).trim();
  return text && !text.endsWith('%') && !Number.isNaN(Number(text)) ? `${text}%` : text;
};
const distance = (price, level) => {
  const from = toNumber(price);
  const to = toNumber(level);
  return from > 0 && to > 0 ? `${to >= from ? '+' : ''}${(((to - from) / from) * 100).toFixed(2)}%` : '';
};
// The pair or asset shown as the signal's name, e.g. SOL/USDT, EURUSD or AAPL.
const pairLabel = (post) => String(post.pair || post.coin || post.title || 'Signal').trim().toUpperCase();
const signalLabel = (post) => post.label || (post.index ? `Signal #${post.index}` : 'Signal');
const signalTime = (post) => post.time || new Date(post.created * 1000).toLocaleString();

// Round coin logo: the uploaded logo, else the coin's public icon, else its first letter.
function coinLogo(post) {
  const holder = el('span', 'coin-logo');
  const symbol = String(post.coin || '').trim();
  const letter = () => { holder.replaceChildren(); holder.textContent = (symbol[0] || '•').toUpperCase(); };
  if (!post.logo && !symbol) { letter(); return holder; }
  const image = el('img');
  image.alt = '';
  image.loading = 'lazy';
  image.src = post.logo || `https://assets.coincap.io/assets/icons/${encodeURIComponent(symbol.toLowerCase())}@2x.png`;
  image.addEventListener('error', letter);
  holder.append(image);
  return holder;
}

function coinLink(label, href) {
  const link = el('a', 'nav-link', `${label} ↗`);
  link.href = href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}

async function coinInfo(symbol) {
  const key = symbol.toLowerCase();
  if (COIN_CACHE.has(key)) return COIN_CACHE.get(key);
  const search = await fetchJson(`https://api.coingecko.com/api/v3/search?query=${encodeURIComponent(symbol)}`);
  const match = (search.coins || [])
    .filter((coin) => String(coin.symbol).toLowerCase() === key)
    .sort((a, b) => (a.market_cap_rank || 1e9) - (b.market_cap_rank || 1e9))[0];
  if (!match) throw new Error('Coin not found');
  const data = await fetchJson(`https://api.coingecko.com/api/v3/coins/${match.id}?localization=false&tickers=false&community_data=false&developer_data=false&sparkline=false`);
  COIN_CACHE.set(key, data);
  return data;
}

async function loadCoinAbout(symbol, container) {
  const upper = symbol.toUpperCase();
  try {
    const coin = await coinInfo(symbol);
    const market = coin.market_data || {};
    const price = market.current_price && market.current_price.usd;
    const change = market.price_change_percentage_24h;
    const html = (coin.description && coin.description.en) || '';
    const description = new DOMParser().parseFromString(html, 'text/html').body.textContent.trim();
    container.replaceChildren(el('h4', null, `About ${coin.name} (${upper})`));
    const facts = el('dl', 'detail');
    [
      ['Live price', price ? `$${price.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: price < 1 ? 6 : 2 })}` : ''],
      ['24h change', Number.isFinite(change) ? `${change > 0 ? '+' : ''}${change.toFixed(2)}%` : ''],
      ['Market cap', market.market_cap && market.market_cap.usd ? compactUsd.format(market.market_cap.usd) : ''],
      ['Rank', coin.market_cap_rank ? `#${coin.market_cap_rank}` : ''],
    ].forEach(([label, value]) => {
      if (!value) return;
      const row = el('div');
      row.append(el('dt', null, label), el('dd', null, value));
      facts.append(row);
    });
    container.append(facts);
    if (description) {
      container.append(el('p', 'post-body', description.length > 520 ? `${description.slice(0, 520).trim()}…` : description));
    }
    const links = el('p', 'coin-links');
    links.append(coinLink('CoinGecko page', `https://www.coingecko.com/en/coins/${encodeURIComponent(coin.id)}`));
    const site = coin.links && coin.links.homepage && coin.links.homepage[0];
    if (site && /^https?:\/\//.test(site)) links.append(coinLink('Website', site));
    container.append(links);
  } catch (error) {
    const links = el('p', 'coin-links');
    links.append(coinLink('Search on CoinGecko', `https://www.coingecko.com/en/search?query=${encodeURIComponent(upper)}`));
    container.replaceChildren(el('h4', null, `About ${upper}`), el('p', 'muted', 'Live coin info could not be loaded right now.'), links);
  }
}

// Clicking a signal opens its coin page: the signal's numbers plus live info about the coin.
function openSignal(post) {
  if (globalThis.openSignalDetail) { globalThis.openSignalDetail(post); return; }
  const side = SIDE[post.direction];
  const overlay = el('div', 'sheet');
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-label', post.title);
  const box = el('div', 'sheet-box');
  const onKey = (event) => { if (event.key === 'Escape') close(); };
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey); };

  const top = el('div', 'sheet-top');
  top.append(el('span', 'market-tag', signalLabel(post)));
  if (side) top.append(el('span', `post-dir big ${post.direction}`, `${side.emoji} ${side.arrow} ${side.label}`));
  const heading = el('div', 'signal-row');
  heading.append(coinLogo(post), el('h3', null, post.title));
  box.append(top, heading);

  const price = post.price || post.entry;
  const rows = el('dl', 'detail');
  const add = (label, value, extra) => {
    if (!value) return;
    const row = el('div');
    row.append(el('dt', null, label), el('dd', null, extra ? `${value} (${extra})` : value));
    rows.append(row);
  };
  add('Index', post.index ? `#${post.index}` : '');
  add('Time', signalTime(post));
  add('Type', side ? side.label : '');
  add('Price', price);
  if (post.entry && post.entry !== price) add('Entry', post.entry);
  add('Probability', withPercent(post.probability));
  add('Liquidation zone', post.zone);
  add(post.strengthLabel || 'Liquidation dominance', post.strength);
  add('Stop loss', post.sl, distance(price, post.sl));
  add('TP1', post.tp1, distance(price, post.tp1));
  add('TP2', post.tp2, distance(price, post.tp2));
  add('TP3', post.tp3, distance(price, post.tp3));
  box.append(rows);
  if (post.body) box.append(el('p', 'post-body', post.body));

  if (post.coin) {
    const about = el('div', 'coin-about');
    about.append(el('h4', null, `About ${String(post.coin).toUpperCase()}`), el('p', 'muted', 'Loading coin info…'));
    box.append(about);
    loadCoinAbout(post.coin, about);
  }
  box.append(el('p', 'pay-note', 'Percentages show the distance from the price. For information only, not financial advice.'));
  const button = el('button', 'btn', 'Close');
  button.type = 'button';
  button.addEventListener('click', close);
  box.append(button);
  overlay.append(box);
  overlay.addEventListener('click', (event) => { if (event.target === overlay) close(); });
  document.addEventListener('keydown', onKey);
  document.body.append(overlay);
  button.focus();
}

function renderSignal(post, onDelete) {
  const card = el('article', 'post-card post-signal');
  card.tabIndex = 0;
  card.setAttribute('role', 'button');
  card.setAttribute('aria-label', `Open ${pairLabel(post)} signal`);
  const head = el('div', 'post-head');
  head.append(el('span', 'market-tag', signalLabel(post)));
  const side = SIDE[post.direction];
  if (side) head.append(el('span', `post-dir ${post.direction}`, `${side.emoji} ${side.arrow} ${side.label}`));
  head.append(el('time', 'post-time', signalTime(post)));
  const title = el('div', 'signal-row');
  title.append(coinLogo(post), el('h3', null, pairLabel(post)));
  card.append(head, title);

  const levels = el('dl', 'levels');
  [['Entry', post.price || post.entry], ['TP1', post.tp1], ['TP2', post.tp2], ['TP3', post.tp3], ['Stop loss', post.sl],
   ['Timeframe', post.timeframe], ['Liq. zone', post.zone], [post.strengthLabel || 'Dominance', post.strength]].forEach(([label, value]) => {
    if (!value) return;
    const box = el('div');
    box.append(el('dt', null, label), el('dd', null, value));
    levels.append(box);
  });
  if (levels.children.length) card.append(levels);
  card.append(el('p', 'tap-hint', 'Tap for the live chart, technical summary and a demo test trade'));
  if (globalThis.attachVotes) globalThis.attachVotes(card, post);

  const open = () => openSignal(post);
  card.addEventListener('click', open);
  card.addEventListener('keydown', (event) => {
    if (event.target !== card) return; // keys on the vote buttons must not open the card
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open(); }
  });
  if (onDelete) {
    const remove = el('button', 'link-btn danger', 'Delete');
    remove.type = 'button';
    remove.addEventListener('click', (event) => { event.stopPropagation(); onDelete(post); });
    card.append(remove);
  }
  return card;
}

function renderPost(post, onDelete) {
  if (post.kind === 'signal') return renderSignal(post, onDelete);
  const card = el('article', `post-card post-${post.kind}`);
  const head = el('div', 'post-head');
  head.append(el('span', 'market-tag', KIND_LABEL[post.kind] || post.kind));
  head.append(el('time', 'post-time', new Date(post.created * 1000).toLocaleString()));
  card.append(head, el('h3', null, post.title));
  if (post.image) {
    const image = el('img', 'post-image');
    image.src = post.image;
    image.alt = '';
    image.loading = 'lazy';
    card.append(image);
  }
  if (post.body) card.append(el('p', 'post-body', post.body));
  if (onDelete) {
    const button = el('button', 'link-btn danger', 'Delete');
    button.type = 'button';
    button.addEventListener('click', () => onDelete(post));
    card.append(button);
  }
  return card;
}
