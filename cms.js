(() => {
  // --- helpers (no DOM here)
  const STORE = 'fs_cms';
  const ALIASES = {
    stop_loss: 'sl', stoploss: 'sl', tp: 'tp1', take_profit: 'tp1', take_profit_1: 'tp1', take_profit_2: 'tp2',
    symbol: 'coin', pair: 'coin', side: 'direction', note: 'body', notes: 'body', message: 'body', text: 'body', content: 'body',
  };

  const toB64 = (text) => {
    let bin = '';
    new TextEncoder().encode(text).forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin);
  };
  const fromB64 = (b64) => new TextDecoder().decode(Uint8Array.from(atob(b64.replace(/\s/g, '')), (c) => c.charCodeAt(0)));

  function parseCsv(text) {
    const rows = [];
    let row = [];
    let cell = '';
    let quoted = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
        else if (c === '"') quoted = false;
        else cell += c;
      } else if (c === '"') quoted = true;
      else if (c === ',') { row.push(cell); cell = ''; }
      else if (c === '\n' || c === '\r') {
        if (c === '\r' && text[i + 1] === '\n') i++;
        row.push(cell); rows.push(row); row = []; cell = '';
      } else cell += c;
    }
    if (cell || row.length) { row.push(cell); rows.push(row); }
    return rows.filter((r) => r.some((v) => v.trim()));
  }

  function normalise(raw) {
    const row = {};
    for (const [key, value] of Object.entries(raw)) {
      const name = String(key).trim().toLowerCase().replace(/\s+/g, '_');
      row[ALIASES[name] || name] = value == null ? '' : String(value).trim();
    }
    return row;
  }

  function rowsFromFile(name, text) {
    text = text.replace(/^\uFEFF/, '');
    let raw;
    if (/\.json$/i.test(name)) {
      let data;
      try { data = JSON.parse(text); } catch (error) { throw new Error(`Invalid JSON: ${error.message}`); }
      if (data && !Array.isArray(data) && typeof data === 'object') data = data.signals || [data];
      if (!Array.isArray(data) || !data.every((r) => r && typeof r === 'object')) {
        throw new Error('JSON must be a list of signal objects, or {"signals": [...]}.');
      }
      raw = data;
    } else if (/\.csv$/i.test(name)) {
      const table = parseCsv(text);
      if (table.length < 2) throw new Error('The CSV needs a header row and at least one signal.');
      const [head, ...rest] = table;
      raw = rest.map((cells) => Object.fromEntries(head.map((h, i) => [h, cells[i] ?? ''])));
    } else {
      throw new Error('Choose a .csv or .json file.');
    }
    const rows = raw.map(normalise).filter((r) => Object.values(r).some(Boolean));
    if (!rows.length) throw new Error('The file has no signal rows.');
    if (rows.length > 200) throw new Error('Too many rows (the limit is 200).');
    return rows;
  }

  function rowToSignal(row, index, now) {
    const coin = (row.coin || '').toUpperCase();
    const side = (row.direction || '').toLowerCase();
    const direction = ['long', 'buy', 'up'].includes(side) ? 'long' : ['short', 'sell', 'down'].includes(side) ? 'short' : '';
    const title = row.title || [coin, direction.toUpperCase()].filter(Boolean).join(' ') || `Signal ${index + 1}`;
    return {
      id: now + index, kind: 'signal', title: title.slice(0, 120), body: (row.body || '').slice(0, 5000),
      coin, direction, entry: row.entry || '', sl: row.sl || '', tp1: row.tp1 || '', tp2: row.tp2 || '',
      image: null, created: Math.floor(now / 1000),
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

  async function imageToJpegBase64(file, maxSide = 1200) {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.82));
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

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
        <div class="panel">
          <h2>Upload signals (CSV or JSON)</h2>
          <p class="pay-note">Columns: coin, direction, entry, sl, tp1, tp2, body (optional: title). The file replaces all current signals.</p>
          <label>File <input id="cms-file" type="file" accept=".csv,.json" /></label>
          <button class="btn" type="button" id="cms-upload">Replace signals</button>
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

  $('#cms-upload').addEventListener('click', (event) => busy(event.currentTarget, async () => {
    const file = $('#cms-file').files[0];
    if (!file) throw new Error('Choose a .csv or .json file first.');
    const now = Date.now();
    const signals = rowsFromFile(file.name, await file.text()).map((row, i) => rowToSignal(row, i, now));
    await savePosts((posts) => [...signals, ...posts.filter((p) => p.kind !== 'signal')]);
    $('#cms-file').value = '';
    await refreshList();
    say(`Published ${signals.length} signal(s), replacing the old ones. The site updates in about a minute.`, true);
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
      const path = `data/img/${id}.jpg`;
      await gh(`contents/${path}`, {
        method: 'PUT',
        body: JSON.stringify({ message: 'Add image', content: await imageToJpegBase64(image), branch: cfg().branch }),
      });
      post.image = path;
    }
    await savePosts((posts) => [post, ...posts]);
    $('#cms-title').value = '';
    $('#cms-body').value = '';
    $('#cms-image').value = '';
    await refreshList();
    say('Published. The site updates in about a minute.', true);
  }));
})();
