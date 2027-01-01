// The full Signal Detail screen (opened by tapping any signal).
(() => {
  const LIB = 'https://cdnjs.cloudflare.com/ajax/libs/lightweight-charts/4.1.3/lightweight-charts.standalone.production.js';
  const GREEN = '#14e57a';
  const RED = '#ff5d6c';
  let libPromise = null;

  function loadLib() {
    if (globalThis.LightweightCharts) return Promise.resolve();
    libPromise = libPromise || new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = LIB;
      script.onload = resolve;
      script.onerror = () => { libPromise = null; reject(new Error('The chart library could not be loaded.')); };
      document.head.append(script);
    });
    return libPromise;
  }

  const number = (value) => { const n = parseFloat(String(value == null ? '' : value).replace(/[$,\s%]/g, '')); return n > 0 ? n : null; };
  const change = (from, to) => (from && to ? `${to >= from ? '+' : ''}${(((to - from) / from) * 100).toFixed(2)}%` : '');

  function indicatorSet(rows) {
    const closes = rows.map((c) => c.close);
    return { e20: Market.ema(closes, 20), e50: Market.ema(closes, 50), e200: Market.ema(closes, 200), rsi: Market.rsi(closes), macd: Market.macd(closes) };
  }

  function buildCharts(host, post, support, resistance) {
    const L = globalThis.LightweightCharts;
    const options = (box, height) => ({
      width: box.clientWidth || 320, height,
      layout: { background: { color: 'transparent' }, textColor: '#8fb0a8', fontSize: 11 },
      grid: { vertLines: { color: '#14302d' }, horzLines: { color: '#14302d' } },
      rightPriceScale: { borderColor: '#1b3a38' },
      timeScale: { borderColor: '#1b3a38', timeVisible: true, secondsVisible: false },
    });
    const block = (label, height) => {
      const wrap = el('div', 'chart-block');
      if (label) wrap.append(el('p', 'chart-label', label));
      const box = el('div', 'chart-box');
      wrap.append(box);
      host.append(wrap);
      return { box, chart: L.createChart(box, options(box, height)) };
    };

    const main = block('Price · EMA 20 (yellow) · EMA 50 (blue) · EMA 200 (purple) · Volume · Support and resistance', 340);
    const rsiBlock = block('RSI 14 · Overbought above 70 · Oversold below 30', 130);
    const macdBlock = block('MACD 12, 26, 9', 140);
    const chart = main.chart;

    const candleS = chart.addCandlestickSeries({ upColor: GREEN, downColor: RED, borderVisible: false, wickUpColor: GREEN, wickDownColor: RED });
    const volumeS = chart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false });
    chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    const line = (target, color, width = 1) => target.addLineSeries({ color, lineWidth: width, priceLineVisible: false, lastValueVisible: false });
    const e20 = line(chart, '#f5c542');
    const e50 = line(chart, '#5aa9ff');
    const e200 = line(chart, '#b18cff', 2);

    const rsiS = line(rsiBlock.chart, '#b18cff', 2);
    rsiS.createPriceLine({ price: 70, color: RED, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: 'Overbought 70' });
    rsiS.createPriceLine({ price: 30, color: GREEN, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: 'Oversold 30' });
    rsiS.createPriceLine({ price: 50, color: '#3b5f5a', lineWidth: 1, lineStyle: 1, axisLabelVisible: false, title: '' });
    const macdHist = macdBlock.chart.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
    const macdLine = line(macdBlock.chart, '#5aa9ff', 2);
    const macdSignal = line(macdBlock.chart, '#f5c542', 1);

    // Entry, take profits and stop loss drawn straight on the chart.
    const entry = number(post.price || post.entry);
    const marks = [];
    const mark = (price, color, title, style) => {
      if (!price) return;
      marks.push(price);
      candleS.createPriceLine({ price, color, lineWidth: 2, lineStyle: style, axisLabelVisible: true, title });
    };
    mark(entry, '#ffffff', 'Entry', 0);
    [1, 2, 3].forEach((n) => mark(number(post[`tp${n}`]), GREEN, `TP${n}`, 2));
    mark(number(post.sl), RED, 'SL', 0);
    support.forEach((p) => candleS.createPriceLine({ price: p, color: '#5aa9ff', lineWidth: 1, lineStyle: 1, axisLabelVisible: true, title: 'Support' }));
    resistance.forEach((p) => candleS.createPriceLine({ price: p, color: '#ff9f5a', lineWidth: 1, lineStyle: 1, axisLabelVisible: true, title: 'Resistance' }));
    // keep the entry, TP and SL lines inside the visible price range
    candleS.applyOptions({
      autoscaleInfoProvider: (original) => {
        const result = original();
        if (result && result.priceRange && marks.length) {
          result.priceRange.minValue = Math.min(result.priceRange.minValue, ...marks);
          result.priceRange.maxValue = Math.max(result.priceRange.maxValue, ...marks);
        }
        return result;
      },
    });

    const charts = [main.chart, rsiBlock.chart, macdBlock.chart];
    let syncing = false;
    charts.forEach((source) => source.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (syncing || !range) return;
      syncing = true;
      charts.forEach((other) => { if (other !== source) other.timeScale().setVisibleLogicalRange(range); });
      syncing = false;
    }));
    const resize = () => [main, rsiBlock, macdBlock].forEach((b) => b.chart.applyOptions({ width: b.box.clientWidth }));
    window.addEventListener('resize', resize);

    const points = (rows, values) => rows.map((c, i) => ({ time: c.time, value: values[i] })).filter((p) => p.value != null);
    const bar = (c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close });
    const vol = (c) => ({ time: c.time, value: c.volume, color: c.close >= c.open ? 'rgba(20,229,122,.4)' : 'rgba(255,93,108,.4)' });
    const histColor = (v) => (v >= 0 ? 'rgba(20,229,122,.7)' : 'rgba(255,93,108,.7)');

    return {
      setAll(rows) {
        const s = indicatorSet(rows);
        candleS.setData(rows.map(bar));
        volumeS.setData(rows.map(vol));
        e20.setData(points(rows, s.e20));
        e50.setData(points(rows, s.e50));
        e200.setData(points(rows, s.e200));
        rsiS.setData(points(rows, s.rsi));
        macdLine.setData(points(rows, s.macd.line));
        macdSignal.setData(points(rows, s.macd.signal));
        macdHist.setData(points(rows, s.macd.hist).map((p) => ({ ...p, color: histColor(p.value) })));
        main.chart.timeScale().fitContent();
      },
      updateLast(rows) {
        const s = indicatorSet(rows);
        const i = rows.length - 1;
        const c = rows[i];
        candleS.update(bar(c));
        volumeS.update(vol(c));
        const put = (target, values, extra) => { if (values[i] != null) target.update({ time: c.time, value: values[i], ...(extra ? { color: extra(values[i]) } : {}) }); };
        put(e20, s.e20); put(e50, s.e50); put(e200, s.e200); put(rsiS, s.rsi);
        put(macdLine, s.macd.line); put(macdSignal, s.macd.signal); put(macdHist, s.macd.hist, histColor);
      },
      destroy() { window.removeEventListener('resize', resize); charts.forEach((c) => c.remove()); },
    };
  }

  function openDetail(post) {
    const pair = Market.parsePair(post);
    const label = pairLabel(post);
    const timeframe = Market.normalizeTf(post.timeframe);
    const side = SIDE[post.direction];
    const entry = number(post.price || post.entry);

    const screen = el('div', 'detail-screen');
    screen.setAttribute('role', 'dialog');
    screen.setAttribute('aria-modal', 'true');
    screen.setAttribute('aria-label', `${label} signal`);
    const bar = el('div', 'detail-bar');
    const back = el('button', 'link-btn', '← Back');
    back.type = 'button';
    bar.append(back, el('strong', null, label));
    if (side) bar.append(el('span', `post-dir big ${post.direction}`, `${side.emoji} ${side.arrow} ${side.label}`));
    bar.append(el('span', 'market-tag', timeframe));
    const body = el('div', 'detail-body');
    screen.append(bar, body);

    // Pair, direction, entry, 3 take profits, stop loss, timeframe
    const head = el('div', 'panel');
    const title = el('div', 'signal-row');
    title.append(coinLogo(post), el('h2', null, label));
    head.append(title, el('p', 'pay-note', `${signalLabel(post)} · ${signalTime(post)}`));
    const levels = el('dl', 'detail');
    const add = (name, value, klass, vs) => {
      if (!value) return;
      const row = el('div', klass);
      row.append(el('dt', null, name), el('dd', null, vs ? `${Market.fmt(value)} (${change(entry, value)})` : Market.fmt(value)));
      levels.append(row);
    };
    const row = (name, text) => { const r = el('div'); r.append(el('dt', null, name), el('dd', null, text)); levels.append(r); };
    row('Pair / asset', label);
    row('Direction', side ? `${side.emoji} ${side.label}` : 'Not set');
    row('Timeframe', timeframe);
    add('Entry price', entry);
    [1, 2, 3].forEach((n) => add(`Take profit ${n}`, number(post[`tp${n}`]), 'tp-row', true));
    add('Stop loss', number(post.sl), 'sl-row', true);
    if (post.strength) row(post.strengthLabel || 'Strength', post.strength);
    head.append(levels);
    if (post.body) head.append(el('p', 'post-body', post.body));

    const chartCard = el('div', 'panel');
    const live = el('p', 'chart-live', '');
    const reload = el('button', 'link-btn', 'Refresh price');
    reload.type = 'button';
    const status = el('p', 'muted', 'Loading live chart…');
    const host = el('div', 'chart-host');
    chartCard.append(el('h3', null, 'Live chart'), live, reload, status, host);

    const summaryCard = el('div', 'panel');
    const summary = el('ul', 'diag');
    summaryCard.append(el('h3', null, 'Technical summary'), summary);

    const demo = Demo.renderPanel(post, pair, label);
    body.append(head, chartCard, summaryCard, demo.node);
    if (post.coin) {
      const about = el('div', 'panel coin-about');
      about.append(el('h4', null, `About ${String(post.coin).toUpperCase()}`), el('p', 'muted', 'Loading coin info…'));
      body.append(about);
      loadCoinAbout(post.coin, about);
    }
    const bottomBack = el('button', 'btn secondary', '← Back to signals');
    bottomBack.type = 'button';
    body.append(bottomBack);
    body.append(el('p', 'pay-note', 'Signals are based on market analysis and top trader strategies. For information only, not financial advice. Demo trades use virtual money.'));

    let candles = [];
    let charts = null;
    let timer = 0;
    let closed = false;
    let pushed = false;

    function paintSummary() {
      if (!candles.length) return;
      const s = Market.summarize(candles, post);
      live.textContent = `Live price ${Market.fmt(s.price)}${entry ? ` · ${change(entry, s.price)} from entry` : ''}`;
      const item = (name, value, note, klass) => {
        const li = el('li', klass || '');
        li.append(el('strong', null, `${name}: ${value}`), el('span', null, note));
        return li;
      };
      const cls = (v) => (['Bullish', 'BUY', 'Oversold', 'Strong'].includes(v) ? 'diag-ok' : ['Bearish', 'SELL', 'Overbought'].includes(v) ? 'diag-bad' : '');
      summary.replaceChildren(
        item('Trend', s.trend, s.notes.trend, cls(s.trend)),
        item('RSI condition', s.rsiState, s.notes.rsi, cls(s.rsiState)),
        item('Momentum', s.momentum, s.notes.momentum, cls(s.momentum)),
        item('Overall bias', s.bias, s.matchesSignal || 'Combined from EMA trend, RSI and MACD.', cls(s.bias)),
        item('Support', s.support.length ? s.support.map(Market.fmt).join(' · ') : 'none found nearby', 'Nearest levels below the price (blue dotted lines).'),
        item('Resistance', s.resistance.length ? s.resistance.map(Market.fmt).join(' · ') : 'none found nearby', 'Nearest levels above the price (orange dotted lines).'),
      );
    }

    async function refresh(manual = false) {
      try {
        const recent = await Market.candles(pair, timeframe, 3);
        recent.forEach((c) => {
          const last = candles[candles.length - 1];
          if (c.time === last.time) candles[candles.length - 1] = c;
          else if (c.time > last.time) candles.push(c);
        });
        if (charts && !closed) { charts.updateLast(candles); paintSummary(); }
      } catch (error) {
        if (manual) live.textContent = 'Could not refresh the price right now. Try again in a moment.';
      }
    }

    async function start() {
      if (!pair) { status.textContent = 'A live chart is not available for this pair yet. Crypto pairs such as BTC/USDT, ETH/USDT or SOL/USDT have charts.'; return; }
      try {
        await loadLib();
        candles = await Market.candles(pair, timeframe, 500);
      } catch (error) {
        status.textContent = 'The live chart could not be loaded right now. Please try again in a moment.';
        return;
      }
      if (closed) return;
      status.remove();
      const sr = Market.levels(candles, candles[candles.length - 1].close);
      charts = buildCharts(host, post, sr.support, sr.resistance);
      charts.setAll(candles);
      paintSummary();
      timer = setInterval(() => refresh(), 4000);
    }

    function close() {
      if (closed) return;
      closed = true;
      clearInterval(timer);
      if (charts) charts.destroy();
      demo.dispose();
      screen.remove();
      document.body.style.overflow = '';
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('popstate', onPop);
      if (pushed) { pushed = false; history.back(); }
    }
    const onKey = (event) => { if (event.key === 'Escape') close(); };
    const onPop = () => { pushed = false; close(); };

    const floatBack = el('button', 'float-back', '← Back');
    floatBack.type = 'button';
    screen.append(floatBack);
    [back, floatBack, bottomBack].forEach((button) => button.addEventListener('click', close));
    reload.addEventListener('click', async () => {
      reload.disabled = true;
      reload.textContent = 'Refreshing…';
      await refresh(true);
      reload.disabled = false;
      reload.textContent = 'Refresh price';
    });
    document.addEventListener('keydown', onKey);
    window.addEventListener('popstate', onPop);
    try { history.pushState({ signalDetail: true }, ''); pushed = true; } catch (error) { /* no history */ }
    document.body.style.overflow = 'hidden';
    document.body.append(screen);
    back.focus();
    start();
  }

  globalThis.openSignalDetail = openDetail;
})();
