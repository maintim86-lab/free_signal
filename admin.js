const $ = (selector) => document.querySelector(selector);
const msg = $('#post-msg');

async function call(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    throw new Error("Can't reach the server. Make sure server.py is running.");
  }
  const data = await response.json().catch(() => null);
  if (!data) {
    throw new Error(response.status >= 500
      ? `The server is down or restarting (HTTP ${response.status}). Wait a minute and try again, or check your host's logs.`
      : `The server API isn't responding (HTTP ${response.status}). Static hosts such as GitHub Pages can't run server.py.`);
  }
  if (!response.ok) {
    const failure = new Error(data.error || 'Request failed');
    failure.status = response.status;
    throw failure;
  }
  return data;
}

async function loadList() {
  const { posts } = await call('GET', '/api/posts');
  $('#post-list').replaceChildren(...(posts.length
    ? posts.map((p) => renderPost(p, removePost))
    : [el('p', 'muted', 'Nothing posted yet.')]));
}

async function removePost(post) {
  if (!confirm(`Delete "${post.title}"?`)) return;
  try {
    await call('DELETE', `/api/posts/${post.id}`);
    loadList();
  } catch (error) {
    alert(error.message);
  }
}

$('#kind').addEventListener('change', () => {
  $('#signal-fields').hidden = $('#kind').value !== 'signal';
});

$('#post-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  msg.className = 'form-msg';
  msg.textContent = '';
  const body = { kind: $('#kind').value, title: $('#title').value, body: $('#body').value };
  if (body.kind === 'signal') {
    ['coin', 'direction', 'entry', 'sl', 'tp1', 'tp2'].forEach((key) => { body[key] = $(`#${key}`).value; });
  }
  try {
    await call('POST', '/api/posts', body);
    event.target.reset();
    $('#signal-fields').hidden = false;
    msg.className = 'form-msg ok';
    msg.textContent = 'Published.';
    loadList();
  } catch (error) {
    if (error.status === 403) {
      show(false);
      $('#gate-msg').textContent = 'Session expired. Enter your password again.';
      return;
    }
    msg.textContent = error.message;
  }
});

$('#logout').addEventListener('click', async () => {
  await call('POST', '/api/logout', {}).catch(() => {});
  location.href = './';
});

function show(isAdmin) {
  $('#gate').hidden = isAdmin;
  $('#dash').hidden = !isAdmin;
  if (isAdmin) loadList();
}

$('#gate-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('#gate-msg').textContent = '';
  try {
    await call('POST', '/api/admin-login', { password: $('#admin-pw').value });
    $('#admin-pw').value = '';
    show(true);
  } catch (error) {
    $('#gate-msg').textContent = error.message;
  }
});

(async () => {
  let isAdmin = false;
  try {
    const { user } = await call('GET', '/api/me');
    isAdmin = Boolean(user) && user.role === 'admin';
  } catch (error) { /* server not reachable: show the gate */ }
  show(isAdmin);
})();
        
