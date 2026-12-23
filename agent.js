(() => {
  const section = document.querySelector('#agent-section');
  if (!section) return;
  const list = section.querySelector('#agent-list');
  const more = section.querySelector('#agent-more');
  let shown = 12;
  let posts = [];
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
      posts = Array.isArray(data) ? data : [];
      section.hidden = posts.length === 0;
      render();
    } catch (error) {
      section.hidden = true; // no agent data yet
    }
  }

  more.addEventListener('click', () => { shown += 12; render(); });
  load();
  setInterval(load, 60_000);
})();
