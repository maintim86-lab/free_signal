const KIND_LABEL = { signal: 'Signal', blog: 'Blog', update: 'Update' };

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function renderPost(post, onDelete) {
  const card = el('article', `post-card post-${post.kind}`);
  const head = el('div', 'post-head');
  head.append(el('span', 'market-tag', KIND_LABEL[post.kind] || post.kind));
  if (post.kind === 'signal' && post.direction) {
    head.append(el('span', `post-dir ${post.direction}`,
      `${post.coin ? `${post.coin} ` : ''}${post.direction.toUpperCase()}`));
  }
  head.append(el('time', 'post-time', new Date(post.created * 1000).toLocaleString()));
  card.append(head, el('h3', null, post.title));
  if (post.image) {
    const image = el('img', 'post-image');
    image.src = post.image;
    image.alt = '';
    image.loading = 'lazy';
    card.append(image);
  }

  if (post.kind === 'signal') {
    const levels = el('dl', 'levels');
    [['Entry', post.entry], ['Stop loss', post.sl], ['TP1', post.tp1], ['TP2', post.tp2]].forEach(([label, value]) => {
      if (!value) return;
      const box = el('div');
      box.append(el('dt', null, label), el('dd', null, value));
      levels.append(box);
    });
    if (levels.children.length) card.append(levels);
  }
  if (post.body) card.append(el('p', 'post-body', post.body));
  if (onDelete) {
    const button = el('button', 'link-btn danger', 'Delete');
    button.type = 'button';
    button.addEventListener('click', () => onDelete(post));
    card.append(button);
  }
  return card;
      }
