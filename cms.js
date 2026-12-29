(() => {
  // --- helpers (no DOM here)
  const STORE = 'fs_cms';

  const toB64 = (text) => {
    let bin = '';
    new TextEncoder().encode(text).forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin);
  };
  const fromB64 = (b64) => new TextDecoder().decode(Uint8Array.from(atob(b64.replace(/\s/g, '')), (c) => c.charCodeAt(0)));
  const clip = (value, length = 40) => String(value == null ? '' : value).trim().slice(0, length);

  function buildSignal(fields, direction, logo, posts, now) {
    const coin = clip(fields.coin, 14).replace(/^\$/, '').toUpperCase();
    const used = posts.filter((p) => p.kind === 'signal').map((p) => parseInt(p.index, 10)).filter(Number.isFinite);
    const index = clip(fields.index, 10) || String((used.length ? Math.max(...used) : 0) + 1);
    const time = clip(fields.time) || `${new Date(now).toISOString().slice(0, 16).replace('T', ' ')} UTC`;
    const title = [coin, direction ? direction.toUpperCase() : ''].filter(Boolean).join(' ') || 'Signal';
    return {
      id: now, kind: 'signal', index, title, pair: coin, timeframe: clip(fields.timeframe, 4) || '15m', body: clip(fields.body, 5000), coin, logo: logo || null, direction, time,
      price: clip(fields.price), probability: clip(fields.probability), sl: clip(fields.sl),
      tp1: clip(fields.tp1), tp2: clip(fields.tp2), tp3: clip(fields.tp3), image: null, created: Math.floor(now / 1000),
    };
  }

  const cfg = () => { try { return JSON.parse(localStorage.getItem(STORE) || 'null'); } catch (error) { return null; } };

  async function gh(path, options = {}) {
    const { repo, token } = cfg();
    const response = await fetch(`https://api.github.com/repos/${repo}${path ? `/${path}` : ''}`, {
      ...options,
      headers: {
        Accept: 'application/vnd.github+json',
        Authorization: `Bearer ${token}`,
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const failure = new Error(data.message || `GitHub error ${response.status}`);
      failure.status = response.status;
      throw failure;
    }
    return data;
  }

  async function readPosts() {
    try {
      const file = await gh(`contents/data/posts.json?ref=${encodeURIComponent(cfg().branch)}`);
      return { posts: JSON.parse(fromB64(file.content)), sha: file.sha };
    } catch (error) {
      if (error.status === 404) return { posts: [], sha: null };
      throw error;
    }
  }

  async function savePosts(change) {
    for (let attempt = 0; ; attempt++) {
      const { posts, sha } = await readPosts();
      const next = change(posts);
      try {
        await gh('contents/data/posts.json', {
          method: 'PUT',
          body: JSON.stringify({
            message: 'Update posts', content: toB64(JSON.stringify(next, null, 2)),
            branch: cfg().branch, ...(sha ? { sha } : {}),
          }),
        });
        return next;
      } catch (error) {
        if (![409, 422].includes(error.status) || attempt >= 2) throw error;
      }
    }
  }
  // --- end helpers

  async function imageToBase64(file, maxSide, type, quality) {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, type, quality));
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  const putImage = async (path, content) => gh(`contents/${path}`, {
    method: 'PUT', body: JSON.stringify({ message: 'Add image', content, branch: cfg().branch }),
  });

  const secret = document.createElement('button');
  secret.type = 'button';
  secret.className = 'secret-btn';
  secret.textContent = '**';
  secret.setAttribute('aria-label', 'Admin');

  const panel = document.createElement('div');
  panel.className = 'cms-panel';
  panel.hidden = true;
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-modal', 'true');
  panel.setAttribute('aria-label', 'Admin tools');
  panel.innerHTML = `
    <div class="cms-inner">
      <div class="panel" id="cms-setup" hidden>
        <h2>✍️ Admin setup</h2>
        <p class="pay-note">One-time setup on this device. The token is saved only in this browser, never on the site.</p>
        <label>Repository <input id="cms-repo" placeholder="owner/repo" autocapitalize="none" autocorrect="off" spellcheck="false" /></label>
        <label>Branch <input id="cms-branch" value="main" autocapitalize="none" autocorrect="off" spellcheck="false" /></label>
        <label>GitHub token <input id="cms-token" type="password" autocapitalize="none" autocorrect="off" spellcheck="false" /></label>
        <button class="btn" type="button" id="cms-save">Save and continue</button>
      </div>
      <div id="cms-main" hidden>
        <div class="panel" id="adm-agent">
          <h2>📈 Get Top Trader Signals</h2>
          <p class="pay-note">Enter a symbol and watch the progress. Then choose whether to post the signal to the dashboard, with or without messaging the bot users.</p>
          <div class="gen-form">
            <input id="adm-pair" placeholder="Trading pair, e.g. BTC, SOL" maxlength="16" autocomplete="off" autocapitalize="characters" spellcheck="false" aria-label="Trading pair" />
            <button class="btn" type="button" id="adm-run">Get Top Trader Signals</button>
            <button class="btn secondary" type="button" id="adm-check">Check setup</button>
          </div>
          <div class="gen-progress" id="adm-progress" hidden>
            <div class="progress"><div class="progress-bar" id="adm-bar"></div></div>
            <p class="gen-stage" id="adm-stage" aria-live="polite"></p>
          </div>
          <p class="form-msg" id="adm-msg" role="status"></p>
          <ul class="diag" id="adm-diag"></ul>
          <div id="adm-result"></div>
        </div>
        <div class="panel">
          <h2>Add a signal</h2>
          <p class="pay-note">Every field is optional. Leave the logo empty to use the coin's logo automatically.</p>
          <div class="grid-fields">
            <label>Pair / asset <input id="sig-coin" placeholder="BTC/USDT, EURUSD, AAPL" maxlength="14" autocapitalize="characters" /></label>
            <label>Timeframe
              <select id="sig-timeframe"><option value="15m">15m</option><option value="5m">5m</option><option value="1h">1h</option><option value="4h">4h</option><option value="1d">1d</option></select>
            </label>
            <label>Type
              <select id="sig-type"><option value="">Not set</option><option value="long">Long 🟢 ▲ Buy</option><option value="short">Short 🔴 ▼ Sell</option></select>
            </label>
            <label>Index <input id="sig-index" placeholder="Auto" inputmode="numeric" maxlength="10" /></label>
            <label>Time <input id="sig-time" placeholder="Now (UTC)" maxlength="40" /></label>
            <label>Price <input id="sig-price" inputmode="decimal" /></label>
            <label>Probability % <input id="sig-probability" inputmode="decimal" /></label>
            <label>Stop loss <input id="sig-sl" inputmode="decimal" /></label>
            <label>TP1 <input id="sig-tp1" inputmode="decimal" /></label>
            <label>TP2 <input id="sig-tp2" inputmode="decimal" /></label>
            <label>TP3 <input id="sig-tp3" inputmode="decimal" /></label>
          </div>
          <label>Coin logo <input id="sig-logo" type="file" accept="image/*" /></label>
          <label>Notes <textarea id="sig-body" rows="3" maxlength="5000"></textarea></label>
          <button class="btn" type="button" id="sig-add">Add signal</button>
        </div>
        <div class="panel">
          <h2>New blog post or update</h2>
          <label>Type <select id="cms-kind"><option value="blog">Blog</option><option value="update">Update</option></select></label>
          <label>Title <input id="cms-title" maxlength="200" /></label>
          <label>Text <textarea id="cms-body" rows="5" maxlength="4000"></textarea></label>
          <label>Image (optional) <input id="cms-image" type="file" accept="image/*" /></label>
          <button class="btn" type="button" id="cms-publish">Publish</button>
        </div>
        <div class="panel"><h2>Published</h2><div class="feed" id="cms-list"></div></div>
      </div>
      <p class="form-msg" id="cms-msg" role="status"></p>
      <p><button class="link-btn" type="button" id="cms-close">Close</button> &nbsp;·&nbsp;
         <button class="link-btn" type="button" id="cms-signout">Forget this device</button></p>
    </div>`;
  document.body.append(secret, panel);

  const $ = (selector) => panel.querySelector(selector);
  const msg = $('#cms-msg');
  const say = (text, ok = false) => { msg.className = ok ? 'form-msg ok' : 'form-msg'; msg.textContent = text; };
  const friendly = (error) => {
    if (error.status === 401) return 'GitHub rejected the token. Check it and try again.';
    if ([403, 404].includes(error.status)) {
      return 'GitHub says no access. Check the repository name and that the token has Contents: read and write.';
    }
    return error.message;
  };
  const busy = async (button, work) => {
    button.disabled = true;
    say('');
    try { await work(); } catch (error) { say(friendly(error)); } finally { button.disabled = false; }
  };

  async function refreshList() {
    const { posts } = await readPosts();
    $('#cms-list').replaceChildren(...(posts.length ? posts.map((p) => renderPost(p, removePost)) : [el('p', 'muted', 'Nothing published yet.')]));
  }

  async function removePost(post) {
    if (!confirm(`Delete "${post.title}"?`)) return;
    try {
      await savePosts((posts) => posts.filter((p) => p.id !== post.id));
      await refreshList();
      say('Deleted. The site updates in about a minute.', true);
    } catch (error) { say(friendly(error)); }
  }

  function show() {
    const configured = Boolean(cfg());
    $('#cms-setup').hidden = configured;
    $('#cms-main').hidden = !configured;
    if (configured) {
      refreshList().catch((error) => say(friendly(error)));
    } else if (!$('#cms-repo').value && location.hostname.endsWith('.github.io')) {
      const owner = location.hostname.split('.')[0];
      $('#cms-repo').value = `${owner}/${location.pathname.split('/')[1] || location.hostname}`;
    }
  }

  secret.addEventListener('click', () => { panel.hidden = false; say(''); show(); });
  $('#cms-close').addEventListener('click', () => { panel.hidden = true; });
  $('#cms-signout').addEventListener('click', () => { localStorage.removeItem(STORE); say(''); show(); });

  $('#cms-save').addEventListener('click', (event) => busy(event.currentTarget, async () => {
    const repo = $('#cms-repo').value.trim().replace(/^https?:\/\/github\.com\//, '').replace(/\.git$/, '').replace(/\/$/, '');
    const token = $('#cms-token').value.trim();
    const branch = $('#cms-branch').value.trim() || 'main';
    if (!/^[\w.-]+\/[\w.-]+$/.test(repo) || !token) throw new Error('Enter the repository as owner/repo and paste your token.');
    localStorage.setItem(STORE, JSON.stringify({ repo, branch, token }));
    try { await gh(''); } catch (error) { localStorage.removeItem(STORE); throw error; }
    $('#cms-token').value = '';
    show();
  }));

  const botMeta = document.querySelector('meta[name="agent-api"]');
  const botApi = ((botMeta && botMeta.content) || '').trim().replace(/\/$/, '');
  if (!botApi) {
    $('#adm-run').disabled = true;
    $('#adm-check').disabled = true;
    $('#adm-msg').textContent = 'The agent-api address in index.html is empty. Set it to your bot address (for example https://your-bot.up.railway.app) and redeploy.';
  } else {
    const agentRunner = createAgentRunner({
      api: botApi, getToken: () => (cfg() || {}).token, getRepo: () => (cfg() || {}).repo, input: $('#adm-pair'), runButton: $('#adm-run'),
      progress: $('#adm-progress'), bar: $('#adm-bar'), stage: $('#adm-stage'), msg: $('#adm-msg'), result: $('#adm-result'),
      diag: $('#adm-diag'), checkButton: $('#adm-check'),
    });
    $('#adm-run').addEventListener('click', () => agentRunner.run($('#adm-pair').value));
    $('#adm-check').addEventListener('click', () => agentRunner.check());
    $('#adm-pair').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); agentRunner.run($('#adm-pair').value); }
    });
  }

  const SIGNAL_FIELDS = ['coin', 'timeframe', 'index', 'time', 'price', 'probability', 'sl', 'tp1', 'tp2', 'tp3', 'body'];

  $('#sig-add').addEventListener('click', (event) => busy(event.currentTarget, async () => {
    const fields = Object.fromEntries(SIGNAL_FIELDS.map((key) => [key, $(`#sig-${key}`).value]));
    const direction = $('#sig-type').value;
    if (![fields.coin, fields.price, fields.body].some((value) => value.trim())) {
      throw new Error('Enter at least a coin, a price or a note.');
    }
    const now = Date.now();
    let logo = null;
    const logoFile = $('#sig-logo').files[0];
    if (logoFile) {
      logo = `data/img/logo-${now}.png`;
      await putImage(logo, await imageToBase64(logoFile, 160, 'image/png'));
    }
    await savePosts((posts) => [buildSignal(fields, direction, logo, posts, now), ...posts]);
    SIGNAL_FIELDS.forEach((key) => { $(`#sig-${key}`).value = ''; });
    $('#sig-type').value = '';
    $('#sig-logo').value = '';
    await refreshList();
    say('Signal added. The site updates in about a minute.', true);
  }));

  $('#cms-publish').addEventListener('click', (event) => busy(event.currentTarget, async () => {
    const title = $('#cms-title').value.trim();
    if (!title) throw new Error('Add a title.');
    const id = Date.now();
    const post = {
      id, kind: $('#cms-kind').value, title: title.slice(0, 200), body: $('#cms-body').value.trim().slice(0, 4000),
      image: null, created: Math.floor(id / 1000),
    };
    const image = $('#cms-image').files[0];
    if (image) {
      post.image = `data/img/${id}.jpg`;
      await putImage(post.image, await imageToBase64(image, 1200, 'image/jpeg', 0.82));
    }
    await savePosts((posts) => [post, ...posts]);
    $('#cms-title').value = '';
    $('#cms-body').value = '';
    $('#cms-image').value = '';
    await refreshList();
    say('Published. The site updates in about a minute.', true);
  }));
})();
