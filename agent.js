(() => {
  const section = document.querySelector('#agent-section');
  if (!section) return;
  const list = section.querySelector('#agent-list');
  const more = section.querySelector('#agent-more');
  let shown = 12;
  let posts = [];
  let local = []; // signals generated on this page, shown at once while the site data file catches up
  let key = '';

  function render() {
    const visible = posts.slice(0, shown);
    const next = JSON.stringify([visible.map((p) => p.id), shown]);
    if (next === key) return;
    key = next;
    list.replaceChildren(...visible.map((post) => renderSignal(post)));
    more.hidden = posts.length <= shown;
  }

  async function load() {
    try {
      const data = await fetchJson(`data/agent-signals.json?t=${Date.now()}`);
      const saved = Array.isArray(data) ? data : [];
      posts = [...local.filter((p) => !saved.some((s) => s.id === p.id)), ...saved];
    } catch (error) {
      posts = [...local]; // no data file yet
    }
    section.hidden = posts.length === 0;
    render();
  }

  document.addEventListener('agent-signal', (event) => {
    const post = event.detail;
    if (!post || posts.some((p) => p.id === post.id)) return;
    local = [post, ...local];
    posts = [post, ...posts];
    section.hidden = false;
    render();
  });

  more.addEventListener('click', () => { shown += 12; render(); });
  load();
  setInterval(load, 60_000);
})();
