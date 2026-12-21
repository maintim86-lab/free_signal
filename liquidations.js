(() => {
  // --- engine (no DOM here)
  const formatPrice = (value) => {
    const n = Number(value);
    return n.toFixed(n >= 1000 ? 1 : n >= 1 ? 3 : n >= 0.01 ? 5 : 8);
  };
  const usdFormat = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', notation: 'compact', maximumFractionDigits: 1 });

  // Binance forceOrder: side SELL = a long position was liquidated, BUY = a short was liquidated.
  function parseForceOrder(item) {
    const o = item && item.o;
    if (!o || typeof o.s !== 'string' || !o.s.endsWith('USDT')) return null;
    const price = Number(o.ap) > 0 ? Number(o.ap) : Number(o.p);
    const qty = Number(o.z) > 0 ? Number(o.z) : Number(o.q);
    const usd = price * qty;
    if (!(price > 0) || !(usd > 0)) return null;
    return { symbol: o.s.slice(0, -4), side: o.S === 'SELL' ? 'long' : 'short', price, usd };
  }

  function createLiqEngine(options = {}) {
    const cfg = {
      windowMs: 15 * 60 * 1000, minUsd: 75000, minEvents: 3, dominance: 0.65, keepDominance: 0.55, maxSignals: 6, ...options,
    };
    const events = new Map();
    const prices = new Map();
    const active = new Map();
    const sum = (rows) => rows.reduce((total, e) => total + e.usd, 0);

    const prune = (now) => {
      for (const [symbol, list] of events) {
        const fresh = list.filter((e) => now - e.t <= cfg.windowMs);
        if (fresh.length) events.set(symbol, fresh); else events.delete(symbol);
      }
    };

    return {
      addEvent(symbol, side, price, usd, t = Date.now()) {
        if (!events.has(symbol)) events.set(symbol, []);
        const list = events.get(symbol);
        list.push({ t, side, price, usd });
        if (list.length > 500) list.shift();
      },
      setPrice(symbol, price) { if (price > 0) prices.set(symbol, price); },
      totals(now = Date.now()) {
        prune(now);
        let long = 0;
        let short = 0;
        for (const list of events.values()) list.forEach((e) => { if (e.side === 'long') long += e.usd; else short += e.usd; });
        return { long, short };
      },
      // Liquidated longs (forced selling) point to a buy zone; liquidated shorts (forced buying) to a sell zone.
      evaluate(now = Date.now()) {
        prune(now);
        const found = [];
        for (const [symbol, list] of events) {
          const longs = list.filter((e) => e.side === 'long');
          const shorts = list.filter((e) => e.side === 'short');
          const longUsd = sum(longs);
          const shortUsd = sum(shorts);
          const side = longUsd >= shortUsd ? 'long' : 'short';
          const rows = side === 'long' ? longs : shorts;
          const domUsd = side === 'long' ? longUsd : shortUsd;
          const share = domUsd / (longUsd + shortUsd);
          const prev = active.get(symbol);
          const needed = prev && prev.liqSide === side ? cfg.keepDominance : cfg.dominance;
          if (domUsd < cfg.minUsd || rows.length < cfg.minEvents || share < needed) { active.delete(symbol); continue; }

          const zoneLow = Math.min(...rows.map((e) => e.price));
          const zoneHigh = Math.max(...rows.map((e) => e.price));
          const cluster = rows.reduce((total, e) => total + e.price * e.usd, 0) / domUsd;
          const last = prices.get(symbol) || cluster;
          const keep = prev && prev.liqSide === side ? prev : { since: now, entry: last };
          const entry = keep.entry;
          const buy = side === 'long';
          let risk = Math.abs(entry - (buy ? zoneLow * 0.998 : zoneHigh * 1.002));
          risk = Math.min(Math.max(risk, entry * 0.004), entry * 0.03);
          const state = {
            symbol, liqSide: side, direction: buy ? 'long' : 'short', since: keep.since, entry,
            stop: buy ? entry - risk : entry + risk,
            tp: [1, 2, 3].map((k) => (buy ? entry + k * risk : entry - k * risk)),
            zoneLow, zoneHigh, cluster, domUsd, share, count: rows.length, price: last,
          };
          active.set(symbol, state);
          found.push(state);
        }
        for (const key of [...active.keys()]) if (!events.has(key)) active.delete(key);
        return found.sort((a, b) => b.domUsd - a.domUsd).slice(0, cfg.maxSignals);
      },
    };
  }

  function signalToPost(s) {
    const buy = s.direction === 'long';
    const pct = Math.round(s.share * 100);
    const clock = new Date(s.since).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const body = buy
      ? `${usdFormat.format(s.domUsd)} of long positions were liquidated in the last 15 minutes (${pct}% of all liquidations on ${s.symbol}), clustered around ${formatPrice(s.cluster)}. Heavy forced selling can mark a capitulation low, so this is a buy zone. The stop sits just below the lowest liquidation (${formatPrice(s.zoneLow)}).`
      : `${usdFormat.format(s.domUsd)} of short positions were liquidated in the last 15 minutes (${pct}% of all liquidations on ${s.symbol}), clustered around ${formatPrice(s.cluster)}. Heavy forced buying can mark a local top, so this is a sell zone. The stop sits just above the highest liquidation (${formatPrice(s.zoneHigh)}).`;
    return {
      id: `auto-${s.symbol}`, kind: 'signal', auto: true, label: 'Auto', title: `${s.symbol} ${buy ? 'LONG' : 'SHORT'}`,
      coin: s.symbol.replace(/^1000+/, ''), direction: s.direction, time: `Since ${clock}`,
      price: formatPrice(s.entry), sl: formatPrice(s.stop), tp1: formatPrice(s.tp[0]), tp2: formatPrice(s.tp[1]), tp3: formatPrice(s.tp[2]),
      zone: `${formatPrice(s.zoneLow)} – ${formatPrice(s.zoneHigh)}`, strength: `${pct}% · ${usdFormat.format(s.domUsd)}`,
      body: `${body} Targets are 1R, 2R and 3R from the entry (the price when the signal formed). This is an automatic heuristic, not financial advice.`,
      created: Math.floor(s.since / 1000),
    };
  }
  // --- end engine

  const section = document.querySelector('.liq');
  if (!section) return;
  const $ = (selector) => section.querySelector(selector);
  const engine = createLiqEngine();
  const recent = [];
  let connected = false;
  let everOpened = false;
  let retry = 0;
  let signalsKey = '';
  let feedKey = '';
  const clock = (time = Date.now()) => new Date(time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

  function render() {
    const now = Date.now();
    const posts = engine.evaluate(now).map(signalToPost);
    const key = JSON.stringify(posts.map((p) => [p.id, p.zone, p.sl, p.strength]));
    if (key !== signalsKey) {
      signalsKey = key;
      $('#liq-signals').replaceChildren(...(posts.length
        ? posts.map((post) => renderSignal(post))
        : [el('p', 'muted', 'No strong liquidation cluster right now. Signals appear here automatically when one forms.')]));
    }
    const totals = engine.totals(now);
    const all = totals.long + totals.short;
    $('#liq-long').textContent = `Longs liquidated ${usdFormat.format(totals.long)}`;
    $('#liq-short').textContent = `Shorts liquidated ${usdFormat.format(totals.short)}`;
    $('#liq-long-bar').style.width = `${all ? (totals.long / all) * 100 : 50}%`;
    $('#liq-short-bar').style.width = `${all ? (totals.short / all) * 100 : 50}%`;

    const latest = recent.length ? recent[0].t : 0;
    if (String(latest) !== feedKey) {
      feedKey = String(latest);
      $('#liq-feed').replaceChildren(...(recent.length ? recent.slice(0, 8).map((e) => {
        const row = el('li');
        row.append(
          el('span', `liq-ev ${e.side}`, e.side === 'long' ? '🔴 Long liquidated' : '🟢 Short liquidated'),
          el('span', null, `${e.symbol} · ${usdFormat.format(e.usd)} @ ${formatPrice(e.price)}`),
          el('time', 'muted', clock(e.t)),
        );
        return row;
      }) : [el('li', 'muted', 'Waiting for the next liquidation…')]));
    }
    if (connected) $('#liq-updated').textContent = `Live · ${clock(now)}`;
  }

  function onMessage(event) {
    let message;
    try { message = JSON.parse(event.data); } catch (error) { return; }
    const payload = message.data !== undefined ? message.data : message;
    const stream = String(message.stream || '');
    if (stream.includes('forceOrder') || (payload && payload.e === 'forceOrder')) {
      (Array.isArray(payload) ? payload : [payload]).forEach((item) => {
        const order = parseForceOrder(item);
        if (!order) return;
        const t = Date.now();
        engine.addEvent(order.symbol, order.side, order.price, order.usd, t);
        engine.setPrice(order.symbol, order.price);
        if (order.usd >= 10000) { recent.unshift({ ...order, t }); recent.length = Math.min(recent.length, 30); }
      });
    } else if (Array.isArray(payload)) {
      payload.forEach((tick) => {
        if (tick && typeof tick.s === 'string' && tick.s.endsWith('USDT')) engine.setPrice(tick.s.slice(0, -4), Number(tick.c));
      });
    }
  }

  function connect() {
    const socket = new WebSocket('wss://fstream.binance.com/stream?streams=!forceOrder@arr/!miniTicker@arr');
    socket.addEventListener('open', () => { connected = true; everOpened = true; retry = 0; });
    socket.addEventListener('message', onMessage);
    socket.addEventListener('close', () => {
      connected = false;
      if (!everOpened && retry >= 3) { section.hidden = true; return; } // Binance futures not reachable from here
      $('#liq-updated').textContent = 'Reconnecting…';
      setTimeout(connect, Math.min(30000, 1000 * 2 ** retry++));
    });
  }

  render();
  setInterval(render, 2000);
  connect();
})();
