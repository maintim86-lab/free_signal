// DEMO trading only: virtual money, nothing here is a real trade.
const Demo = (() => {
  const KEY = 'fs_demo';
  const START_BALANCE = 10000;
  const LEVERAGE = [1, 2, 5, 10, 20, 50, 100];
  const money = (n) => `${n < 0 ? '-' : ''}$${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const signed = (n) => `${n >= 0 ? '+' : '-'}${money(Math.abs(n))}`;

  // ---- logic (no DOM)
  const isLong = (p) => p.direction === 'long';
  const pnl = (p, price) => (isLong(p) ? 1 : -1) * ((price - p.entry) / p.entry) * p.notional;

  function exitFor(p, price) {
    if (p.sl && (isLong(p) ? price <= p.sl : price >= p.sl)) return { reason: 'SL', price: p.sl };
    if (p.tp && (isLong(p) ? price >= p.tp : price <= p.tp)) return { reason: p.tpLabel, price: p.tp };
    if (pnl(p, price) <= -p.amount) return { reason: 'Liquidated', price };
    return null;
  }

  // Candle high/low since the trade opened: a stop loss counts first when one candle touches both levels.
  function exitInRange(p, low, high) {
    const bad = exitFor(p, isLong(p) ? low : high);
    if (bad && bad.reason !== p.tpLabel) return bad;
    return exitFor(p, isLong(p) ? high : low);
  }

  function resolveFromCandles(p, rows, step = 900) {
    for (const c of rows) {
      if (c.time + step <= p.openedAt) continue;
      const out = exitInRange(p, c.low, c.high);
      if (out) return out;
    }
    return null;
  }

  function load() {
    try {
      const saved = JSON.parse(localStorage.getItem(KEY));
      if (saved && Array.isArray(saved.open) && Array.isArray(saved.history)) return saved;
    } catch (error) { /* start fresh */ }
    return { balance: START_BALANCE, open: [], history: [] };
  }
  let account = load();
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(account)); } catch (error) { /* private mode */ } };
  const notify = () => document.dispatchEvent(new CustomEvent('demo-update'));

  function toast(record) {
    const note = el('div', `demo-toast ${record.win ? 'win' : 'loss'}`,
      `DEMO result: ${record.win ? 'WIN' : 'LOSS'} ${signed(record.pnl)} · ${record.pair} ${record.direction === 'long' ? 'BUY' : 'SELL'} · ${record.reason === 'SL' ? 'stop loss hit' : record.reason === 'Liquidated' ? 'liquidated' : `${record.reason} hit`} (test only)`);
    document.body.append(note);
    setTimeout(() => note.remove(), 8000);
  }

  function open(post, pair, label, { amount, leverage, target, livePrice }) {
    const entry = Number(post.price || post.entry);
    const sl = Number(post.sl);
    const tp = Number(post[`tp${target}`]);
    amount = Number(amount);
    leverage = Number(leverage);
    if (!pair) return { error: 'Demo trading needs live prices, which are not available for this pair.' };
    if (!(entry > 0) || !(sl > 0) || !(tp > 0)) return { error: 'This signal needs an entry, a stop loss and the chosen take profit to be tested.' };
    if (!['long', 'short'].includes(post.direction)) return { error: 'This signal has no BUY or SELL direction.' };
    if (!(amount >= 1)) return { error: 'Enter a demo amount of at least $1.' };
    if (!LEVERAGE.includes(leverage)) return { error: 'Choose a leverage.' };
    if (amount > account.balance) return { error: `Not enough demo balance (${money(account.balance)}).` };
    const notional = amount * leverage;
    const now = Math.floor(Date.now() / 1000);
    const position = {
      id: String(Date.now()), signalId: String(post.id), pair: label, base: pair.base, quote: pair.quote, direction: post.direction,
      entry, tp, tpLabel: `TP${target}`, sl, amount, leverage, notional, units: notional / entry, openedAt: now, last: livePrice > 0 ? livePrice : entry,
      updatedAt: livePrice > 0 ? now : 0, checkedAt: now, priceError: '',
    };
    if (livePrice > 0 && exitFor(position, livePrice)) {
      return { error: `The market price (${Market.fmt(livePrice)}) is already past this signal's take profit or stop loss, so it can no longer be tested. Try a newer signal.` };
    }
    account.balance -= amount;
    account.open.unshift(position);
    save();
    notify();
    return { position };
  }

  function close(id, exitPrice, reason) {
    const index = account.open.findIndex((p) => p.id === id);
    if (index < 0) return;
    const [p] = account.open.splice(index, 1);
    const result = reason === 'Liquidated' ? -p.amount : Math.max(pnl(p, exitPrice), -p.amount);
    account.balance += p.amount + result;
    const record = { ...p, exit: exitPrice, pnl: result, win: result > 0, reason, closedAt: Math.floor(Date.now() / 1000) };
    account.history.unshift(record);
    account.history.length = Math.min(account.history.length, 50);
    save();
    toast(record);
    notify();
  }

  const pairOf = (p) => ({ base: p.base, quote: p.quote });
  const nowSec = () => Math.floor(Date.now() / 1000);

  // Updates one position: latest price, then every 20 s the recent 1-minute candles, so a quick
  // touch of the take profit or stop loss between two price checks is not missed.
  async function refresh(p, { deep = false } = {}) {
    try {
      p.last = await Market.price(pairOf(p));
      p.updatedAt = nowSec();
      p.priceError = '';
      const out = exitFor(p, p.last);
      if (out) { close(p.id, out.price, out.reason); return true; }
    } catch (error) {
      p.priceError = error.message || 'No live price';
    }
    if (deep || nowSec() - (p.checkedAt || p.openedAt) >= 20) {
      try {
        const rows = await Market.candles(pairOf(p), '1m', 30);
        p.checkedAt = nowSec();
        const out = resolveFromCandles(p, rows, 60);
        if (out) { close(p.id, out.price, out.reason); return true; }
        if (p.priceError && rows.length) { p.last = rows[rows.length - 1].close; p.updatedAt = nowSec(); p.priceError = ''; }
      } catch (error) {
        if (!p.priceError) p.priceError = error.message || 'No live price';
      }
    }
    return false;
  }

  let ticking = false;
  async function tick(force = false) {
    if (ticking || !account.open.length) return;
    ticking = true;
    try {
      for (const p of [...account.open]) await refresh(p, { deep: force });
    } finally {
      ticking = false;
      save();
      notify();
    }
  }

  async function refreshOne(id) {
    const p = account.open.find((x) => x.id === id);
    if (!p) return;
    await refresh(p, { deep: true });
    save();
    notify();
  }

  // Trades left open while the page was closed or the phone asleep: check the candles since they opened.
  async function resolveWhileAway() {
    for (const p of [...account.open]) {
      try {
        const out = resolveFromCandles(p, await Market.candles(pairOf(p), '15m', 300));
        if (out) close(p.id, out.price, out.reason);
      } catch (error) { /* keep it open */ }
    }
  }

  // ---- screens
  function positionCard(p) {
    const price = p.last || p.entry;
    const value = pnl(p, price);
    const card = el('article', 'demo-card');
    const head = el('div', 'post-head');
    head.append(el('span', 'demo-badge', 'DEMO'), el('span', `post-dir ${p.direction}`, p.direction === 'long' ? '🟢 ▲ BUY' : '🔴 ▼ SELL'),
      el('strong', null, `${p.pair} · ${p.leverage}x`));
    const rows = el('dl', 'levels');
    [['Entry', Market.fmt(p.entry)], ['Now', Market.fmt(price)], [p.tpLabel, Market.fmt(p.tp)], ['Stop loss', Market.fmt(p.sl)],
      ['Margin', money(p.amount)], ['Size', `${p.units.toFixed(4)} ${p.base}`]].forEach(([label, text]) => {
      const box = el('div');
      box.append(el('dt', null, label), el('dd', null, text));
      rows.append(box);
    });
    card.append(head, rows, el('p', `demo-pnl ${value >= 0 ? 'win' : 'loss'}`,
      `Floating P/L ${signed(value)} (${((value / p.amount) * 100).toFixed(1)}% of margin) · demo only`));
    const age = p.updatedAt ? nowSec() - p.updatedAt : null;
    card.append(el('p', p.priceError && (age == null || age > 30) ? 'form-msg' : 'pay-note',
      p.priceError && (age == null || age > 30)
        ? `No live price right now (${p.priceError}). Tap Refresh price.`
        : age == null ? 'Waiting for the first live price…' : `Price updated ${age < 5 ? 'just now' : `${age}s ago`}${Market.sourceFor(pairOf(p)) ? ` · ${Market.sourceFor(pairOf(p))}` : ''}`));
    const actions = el('div', 'gen-actions');
    const reload = el('button', 'btn secondary', 'Refresh price');
    reload.type = 'button';
    reload.addEventListener('click', async () => { reload.disabled = true; reload.textContent = 'Refreshing…'; await refreshOne(p.id); });
    actions.append(reload);
    card.append(actions);
    const stop = el('button', 'link-btn danger', 'Close this demo trade now');
    stop.type = 'button';
    stop.addEventListener('click', () => close(p.id, p.last || p.entry, 'Closed manually'));
    card.append(stop);
    return card;
  }

  function historyRow(r) {
    const row = el('div', 'demo-row');
    row.append(
      el('span', `demo-result ${r.win ? 'win' : 'loss'}`, r.win ? 'WIN' : 'LOSS'),
      el('span', null, `${r.pair} ${r.direction === 'long' ? 'BUY' : 'SELL'} · ${r.reason === 'SL' ? 'stop loss' : r.reason} · ${Market.fmt(r.entry)} → ${Market.fmt(r.exit)}`),
      el('strong', r.win ? 'win' : 'loss', signed(r.pnl)),
      el('time', 'muted', new Date(r.closedAt * 1000).toLocaleString()),
    );
    return row;
  }

  function renderSection() {
    const section = document.querySelector('#demo-section');
    if (!section) return;
    const part = (selector) => section.querySelector(selector);
    part('#demo-balance').textContent = `Demo balance ${money(account.balance)}`;
    part('#demo-open').replaceChildren(...(account.open.length ? account.open.map(positionCard)
      : [el('p', 'muted', 'No open demo trades. Open a signal and tap "Demo Test Trade".')]));
    part('#demo-history').replaceChildren(...(account.history.length ? account.history.slice(0, 20).map(historyRow)
      : [el('p', 'muted', 'No demo trades yet.')]));
  }

  // The "Demo Test Trade" box on the signal detail screen.
  function renderPanel(post, pair, label) {
    const node = el('div', 'panel demo-panel');
    node.append(el('h3', null, 'Demo Test Trade'), el('p', 'demo-banner', 'DEMO · test only · virtual money, no real trades'));
    const body = el('div');
    node.append(body);
    let formOpen = false;
    const mine = () => account.open.find((p) => p.signalId === String(post.id));

    function draw() {
      body.replaceChildren();
      const running = mine();
      if (running) { body.append(positionCard(running)); return; }
      if (!formOpen) {
        const start = el('button', 'btn', 'Demo Test Trade');
        start.type = 'button';
        start.disabled = !pair;
        start.addEventListener('click', () => { formOpen = true; draw(); });
        body.append(start, el('p', pair ? 'pay-note' : 'form-msg', pair
          ? "Opens a demo position with this signal's entry, take profit and stop loss. No real money is used."
          : 'Demo trading needs live prices, which are not available for this pair.'));
        return;
      }
      const amount = el('input');
      amount.type = 'number'; amount.min = '1'; amount.step = '1'; amount.value = '100'; amount.inputMode = 'decimal';
      const leverage = el('select');
      LEVERAGE.forEach((x) => { const o = el('option', null, `${x}x`); o.value = String(x); if (x === 10) o.selected = true; leverage.append(o); });
      const target = el('select');
      [1, 2, 3].filter((n) => Number(post[`tp${n}`]) > 0).forEach((n) => { const o = el('option', null, `TP${n} (${post[`tp${n}`]})`); o.value = String(n); target.append(o); });
      const size = el('p', 'pay-note');
      const msg = el('p', 'form-msg');
      const field = (text, input) => { const label2 = el('label', null, text); label2.append(input); return label2; };
      const update = () => {
        const notional = Number(amount.value) * Number(leverage.value);
        size.textContent = `Demo balance ${money(account.balance)} · position size ${money(notional || 0)} (about ${(notional / Number(post.price || post.entry) || 0).toFixed(4)} ${pair.base})`;
      };
      amount.addEventListener('input', update);
      leverage.addEventListener('change', update);
      update();
      const confirm = el('button', 'btn', 'Confirm demo trade');
      const cancel = el('button', 'link-btn', 'Cancel');
      confirm.type = 'button'; cancel.type = 'button';
      cancel.addEventListener('click', () => { formOpen = false; draw(); });
      confirm.addEventListener('click', async () => {
        confirm.disabled = true;
        msg.textContent = 'Checking the live price…';
        let livePrice = 0;
        try { livePrice = await Market.price(pair); } catch (error) { msg.textContent = error.message; confirm.disabled = false; return; }
        const result = open(post, pair, label, { amount: amount.value, leverage: leverage.value, target: target.value, livePrice });
        if (result.error) { msg.textContent = result.error; confirm.disabled = false; } else formOpen = false;
      });
      const grid = el('div', 'grid-fields');
      grid.append(field('Demo amount ($)', amount), field('Leverage', leverage), field('Close at', target));
      const actions = el('div', 'gen-actions');
      actions.append(confirm, cancel);
      body.append(grid, size, msg, actions, el('p', 'pay-note', "DEMO only. The trade opens at this signal's entry price and closes by itself at the chosen take profit or the stop loss."));
    }

    const onUpdate = () => { if (mine() || !formOpen) draw(); };
    document.addEventListener('demo-update', onUpdate);
    draw();
    return { node, dispose: () => document.removeEventListener('demo-update', onUpdate) };
  }

  function init() {
    renderSection();
    document.addEventListener('demo-update', renderSection);
    const reset = document.querySelector('#demo-reset');
    if (reset) reset.addEventListener('click', () => {
      if (!confirm('Reset the demo account? This clears the demo balance, open demo trades and the demo history.')) return;
      account = { balance: START_BALANCE, open: [], history: [] };
      save();
      notify();
    });
    const all = document.querySelector('#demo-refresh');
    if (all) all.addEventListener('click', async () => {
      all.disabled = true;
      all.textContent = 'Refreshing…';
      await tick(true);
      all.disabled = false;
      all.textContent = 'Refresh prices';
    });
    resolveWhileAway().then(() => tick(true));
    setInterval(tick, 3000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) resolveWhileAway().then(() => tick(true)); });
  }
  if (typeof document !== 'undefined' && document.querySelector && !globalThis.__DEMO_TEST__) init();

  return { renderPanel, open, close, pnl, exitFor, exitInRange, resolveFromCandles, refresh, tick, account: () => account, money, signed };
})();
