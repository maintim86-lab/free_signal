const $ = (selector) => document.querySelector(selector);
const msg = $('#post-msg');

async function call(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Request failed');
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
    msg.textContent = error.message;
  }
});

$('#logout').addEventListener('click', async () => {
  await call('POST', '/api/logout', {}).catch(() => {});
  location.href = 'login.html';
});

(async () => {
  try {
    const { user } = await call('GET', '/api/me');
    if (!user || user.role !== 'admin') throw new Error('not admin');
  } catch (error) {
    location.href = 'login.html';
    return;
  }
  loadList();
})();
