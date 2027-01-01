(() => {
  const section = document.querySelector('#generator');
  if (!section) return;
  const meta = document.querySelector('meta[name="agent-api"]');
  // a bot address typed without https:// still works
  const api = (() => { let v = String((meta && meta.content) || '').trim().replace(/\/+$/, ''); if (v && !/^https?:\/\//i.test(v)) v = `https://${v}`; return v; })();
  if (!api) { section.hidden = true; return; } // the site is not connected to the bot yet

  const POLL_MS = 1000;

  // An anonymous id kept in this browser; the daily limit is counted per id (and per network address) on the server.
  function clientId() {
    try {
      let id = JSON.parse(localStorage.getItem('fs_voter'));
      if (!id) {
        id = (globalThis.crypto && crypto.randomUUID) ? crypto.randomUUID() : `${Date.now()}${Math.random().toString(16).slice(2)}`;
        localStorage.setItem('fs_voter', JSON.stringify(id));
      }
      return String(id);
    } catch (error) { return ''; }
  }
  const MAX_WAIT_MS = 5 * 60 * 1000;
  const form = section.querySelector('#gen-form');
  const input = section.querySelector('#gen-pair');
  const button = section.querySelector('#gen-go');
  const msg = section.querySelector('#gen-msg');
  const result = section.querySelector('#gen-result');
  const progress = section.querySelector('#gen-progress');
  const bar = section.querySelector('#gen-bar');
  const stage = section.querySelector('#gen-stage');
  let busy = false;

  const say = (text, ok = false) => { msg.className = ok ? 'form-msg ok' : 'form-msg'; msg.textContent = text; };
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const minutes = (seconds) => Math.max(1, Math.round(seconds / 60));

  async function call(path, options) {
    let response;
    try {
      response = await fetch(`${api}${path}`, options);
    } catch (error) {
      throw new Error('Could not reach the signal service. Please try again in a moment.');
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const failure = new Error(data.error || `The signal service is unavailable (HTTP ${response.status}).`);
      failure.limit = Boolean(data.limit);
      throw failure;
    }
    return data;
  }
  const send = (path, body) => call(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

  function showProgress(status) {
    progress.hidden = false;
    const waiting = status.status === 'queued';
    bar.style.width = `${waiting ? 4 : Math.max(8, Math.round((status.step / status.total) * 100))}%`;
    stage.textContent = `${waiting ? '' : `Step ${status.step} of ${status.total}: `}${status.message} · ${status.elapsed}s`;
  }

  async function track(job) {
    const startedAt = Date.now();
    let failures = 0;
    for (;;) {
      let status;
      try {
        status = await call(`/status?id=${encodeURIComponent(job)}`);
        failures = 0;
      } catch (error) {
        if (++failures > 3) throw error; // a few hiccups are fine
        await sleep(POLL_MS);
        continue;
      }
      showProgress(status);
      if (status.status === 'done') return status;
      if (status.status === 'error') throw new Error(status.error || 'Could not get a signal for that pair.');
      if (Date.now() - startedAt > MAX_WAIT_MS) throw new Error('This is taking too long. Please try again.');
      await sleep(POLL_MS);
    }
  }

  function summary(done) {
    const parts = ['Posted to the Top Trader Signals feed.'];
    if (done.broadcast) parts.push(`Sent to ${done.notified} bot user${done.notified === 1 ? '' : 's'}.`);
    else if (done.weak) parts.push('Weak signals are not sent to bot users.');
    else parts.push('Bot users already got a signal for this pair recently.');
    if (done.posted === false) parts.push('The website data file could not be updated, so it may not stay on the feed.');
    return parts.join(' ');
  }

  // The agent has finished: show the signal and wait for the visitor to decide.
  function askToPost(job, status) {
    const card = renderSignal(status.post);
    const box = el('div', 'gen-confirm');
    box.append(el('p', null, status.weak
      ? 'This is a weak signal (no clear setup right now). Post it to the dashboard anyway? It will not be sent to bot users.'
      : 'Top trader signal ready. Post it to the dashboard? Posting also sends it to our Telegram bot users.'));
    const actions = el('div', 'gen-actions');
    const yes = el('button', 'btn', 'Post to dashboard');
    const no = el('button', 'link-btn', 'Discard');
    yes.type = 'button';
    no.type = 'button';
    actions.append(yes, no);
    box.append(actions);
    result.replaceChildren(card, box);
    say('Top trader signal ready. Nothing is posted until you confirm.', true);

    no.addEventListener('click', () => { result.replaceChildren(); restoreEmpty(); say('Discarded. Nothing was posted.', true); });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      no.disabled = true;
      say('Posting…', true);
      try {
        const done = await send('/publish', { job });
        result.replaceChildren(renderSignal(done.post));
        document.dispatchEvent(new CustomEvent('agent-signal', { detail: done.post }));
        say(summary(done), true);
      } catch (error) {
        yes.disabled = false;
        no.disabled = false;
        say(error.message);
      }
    });
  }

  const emptyNote = result.querySelector('#gen-empty');
  const restoreEmpty = () => { if (emptyNote && !result.children.length) result.append(emptyNote); };

  async function run(pair) {
    if (busy) return;
    busy = true;
    button.disabled = true;
    result.replaceChildren();
    say(`Loading top trader signal for ${pair.trim().toUpperCase()}…`, true);
    try {
      const start = await send('/generate', { pair, client: clientId() });
      if (start.already_posted) {
        result.replaceChildren(renderSignal(start.post));
        say(`This pair was already posted ${minutes(start.age_seconds)} min ago, so it is on the dashboard. Each pair refreshes every 15 minutes.`, true);
        return;
      }
      showProgress({ status: 'queued', message: 'Starting…', elapsed: 0, step: 0, total: 6 });
      askToPost(start.job, await track(start.job));
    } catch (error) {
      if (error.limit) { location.href = 'premium.html?from=limit'; return; } // daily limit reached: straight to the premium page
      say(error.message);
    } finally {
      progress.hidden = true;
      busy = false;
      button.disabled = false;
      restoreEmpty();
    }
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const pair = input.value.trim();
    if (!pair) { say('Enter a pair like BTC, SOL or ETHUSDT.'); return; }
    run(pair);
  });
  section.querySelectorAll('[data-pair]').forEach((chip) => chip.addEventListener('click', () => {
    input.value = chip.dataset.pair;
    run(chip.dataset.pair);
  }));

  // Tell the visitor straight away if the bot cannot be reached (wrong address, not deployed).
  fetch(`${api}/health`).then((response) => { if (!response.ok) throw new Error('down'); })
    .catch(() => say('The signal service is not reachable right now. Check the agent-api address on the site.'));
})();
