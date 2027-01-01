// Get top trader signals from the admin panel: progress, the signal, then post / post + message bot users / discard.
// The admin's GitHub token is sent to the bot, which checks that it can write to the repository.
function createAgentRunner({ api, getToken, getRepo = () => '', input, progress, bar, stage, msg, result, runButton, diag, checkButton }) {
  const POLL_MS = 1000;
  const MAX_WAIT_MS = 5 * 60 * 1000;
  let busy = false;

  const say = (text, ok = false) => { msg.className = ok ? 'form-msg ok' : 'form-msg'; msg.textContent = text; };
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function call(path, body, auth = Boolean(body)) {
    const options = { headers: {} };
    if (body) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    if (auth) options.headers.Authorization = `Bearer ${getToken()}`;
    let response;
    try {
      response = await fetch(`${api}${path}`, options);
    } catch (error) {
      throw new Error('Could not reach the bot. Check the agent-api address in index.html.');
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.limit ? 'The daily limit applied, so the bot did not recognise you as admin. Tap Check setup.' : data.error || `The bot returned HTTP ${response.status}.`);
    return data;
  }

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
        if (++failures > 3) throw error;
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

  function summary(done, notify) {
    const parts = ['Posted to the Top Trader Signals feed.'];
    if (!notify) parts.push('Bot users were not messaged.');
    else if (done.broadcast) parts.push(`Sent to ${done.notified} bot user${done.notified === 1 ? '' : 's'}.`);
    else parts.push('The bot could not message its users right now.');
    if (done.posted === false) parts.push('The website data file was not updated: check GITHUB_TOKEN and GITHUB_REPO on the bot.');
    return parts.join(' ');
  }

  function askToPost(job, status) {
    const box = el('div', 'gen-confirm');
    box.append(el('p', null, `${status.weak ? 'This is a weak signal (no clear setup right now). ' : ''}Post this signal to the dashboard?`));
    const actions = el('div', 'gen-actions');
    const make = (label, className) => { const button = el('button', className, label); button.type = 'button'; return button; };
    const dashboard = make('Post to dashboard', 'btn');
    const everyone = make('Post + message bot users', 'btn');
    const discard = make('Discard', 'link-btn');
    const all = [dashboard, everyone, discard];
    all.forEach((button) => actions.append(button));
    box.append(actions);
    result.replaceChildren(renderSignal(status.post), box);
    say('Top trader signal ready. Nothing is posted until you choose.', true);

    async function post(notify) {
      all.forEach((button) => { button.disabled = true; });
      say('Posting…', true);
      try {
        const done = await call('/publish', { job, notify });
        result.replaceChildren(renderSignal(done.post));
        document.dispatchEvent(new CustomEvent('agent-signal', { detail: done.post }));
        say(summary(done, notify), true);
      } catch (error) {
        all.forEach((button) => { button.disabled = false; });
        say(error.message);
      }
    }
    dashboard.addEventListener('click', () => post(false));
    everyone.addEventListener('click', () => post(true));
    discard.addEventListener('click', () => { result.replaceChildren(); say('Discarded. Nothing was posted.', true); });
  }

  async function run(rawPair) {
    if (busy) return;
    const pair = String(rawPair || '').trim();
    if (!pair) { say('Enter a pair like BTC, SOL or ETHUSDT.'); return; }
    busy = true;
    runButton.disabled = true;
    result.replaceChildren();
    say(`Loading top trader signal for ${pair.toUpperCase()}…`, true);
    try {
      const start = await call('/generate', { pair });
      showProgress({ status: 'queued', message: 'Starting…', elapsed: 0, step: 0, total: 6 });
      askToPost(start.job, await track(start.job));
    } catch (error) {
      say(error.message);
    } finally {
      progress.hidden = true;
      busy = false;
      runButton.disabled = false;
    }
  }

  // Tests each link in the chain and says which one is broken.
  async function check() {
    if (busy) return;
    busy = true;
    checkButton.disabled = true;
    diag.replaceChildren();
    say('Checking the setup…', true);
    let healthy = true;
    const row = (ok, title, detail) => {
      healthy = healthy && ok;
      const item = el('li', ok ? 'diag-ok' : 'diag-bad');
      item.append(el('strong', null, `${ok ? '✅' : '❌'} ${title}`), el('span', null, detail));
      diag.append(item);
    };
    try {
      row(true, 'This site', globalThis.location ? location.origin : '');
      if (globalThis.location && location.protocol === 'https:' && api.startsWith('http:')) {
        row(false, 'Bot address', `${api} starts with http but this site is https, so the browser blocks it. Use the bot's https address.`);
      } else {
        row(true, 'Bot address', api);
      }
      if (getRepo()) row(true, 'Repository in this panel', getRepo());
      try {
        await call('/health');
        row(true, 'Bot reachable', 'The bot answered.');
      } catch (error) {
        row(false, 'Bot reachable', 'No answer. Check that the bot service is running with a public domain, that the address above is right, and that SITE_ORIGIN on the bot (if you set it) is exactly this site address.');
        return;
      }
      let data;
      try {
        data = await call('/diagnose', null, true);
      } catch (error) {
        const repo = getRepo();
        row(false, 'Admin check', repo ? `${error.message} This panel is set to ${repo}; the bot's GITHUB_REPO variable must be exactly the same.` : error.message);
        return;
      }
      row(true, 'Admin check', 'The bot accepted your GitHub token.');
      data.checks.forEach((c) => row(c.ok, c.name, c.ok || !c.hint ? c.detail : `${c.detail}. ${c.hint}`));
    } finally {
      say(healthy ? 'Everything checks out. If a run still fails, the red message under Run says why.' : 'Fix the ❌ items, redeploy if you changed anything, then check again.', healthy);
      busy = false;
      checkButton.disabled = false;
    }
  }

  return { run, check };
}
