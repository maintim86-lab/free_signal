const $ = (selector) => document.querySelector(selector);
const msg = $('#auth-msg');
let registering = false;

async function api(path, body) {
  let response;
  try {
    response = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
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
  if (!response.ok) throw new Error(data.error || 'Something went wrong. Please try again.');
  return data;
}

$('#auth-toggle').addEventListener('click', () => {
  registering = !registering;
  $('#auth-title').textContent = registering ? 'Create account' : 'Sign in';
  $('#auth-submit').textContent = registering ? 'Create account' : 'Sign in';
  $('#auth-toggle').textContent = registering ? 'Have an account? Sign in' : 'New here? Create an account';
  $('#password').autocomplete = registering ? 'new-password' : 'current-password';
  msg.textContent = '';
});

$('#auth-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  msg.textContent = '';
  const body = { phone: $('#phone').value, password: $('#password').value };
  try {
    if (registering) await api('/api/register', body);
    const { user } = await api('/api/login', body);
    location.href = user.role === 'admin' ? 'admin.html' : './';
  } catch (error) {
    msg.textContent = error.message;
  }
});
