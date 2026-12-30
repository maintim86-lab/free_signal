// Back button (left) and Options menu (right corner) for every page. First option: Add to Home Screen.
(() => {
  const topbar = document.querySelector('.topbar');
  if (!topbar) return;
  const make = (tag, className, text) => { const n = document.createElement(tag); if (className) n.className = className; if (text != null) n.textContent = text; return n; };
  const isHome = Boolean(document.querySelector('#generator'));

  if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
  let installEvent = null;
  window.addEventListener('beforeinstallprompt', (event) => { event.preventDefault(); installEvent = event; });
  window.addEventListener('appinstalled', () => { installEvent = null; });
  const standalone = () => window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;

  function showHelp(title, lines) {
    const overlay = make('div', 'sheet');
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    const box = make('div', 'sheet-box');
    box.append(make('h3', null, title));
    lines.forEach((line) => box.append(make('p', 'post-body', line)));
    const close = make('button', 'btn', 'Close');
    close.type = 'button';
    close.addEventListener('click', () => overlay.remove());
    overlay.addEventListener('click', (event) => { if (event.target === overlay) overlay.remove(); });
    box.append(close);
    overlay.append(box);
    document.body.append(overlay);
    close.focus();
  }

  async function addToHomeScreen() {
    if (standalone()) { showHelp('Add to Home Screen', ['Free Signals is already on your home screen.']); return; }
    if (installEvent) {
      installEvent.prompt();
      try { await installEvent.userChoice; } catch (error) { /* dismissed */ }
      installEvent = null;
      return;
    }
    const ua = navigator.userAgent;
    const ios = /iPhone|iPad|iPod/i.test(ua);
    const inApp = /FBAN|FBAV|Instagram|WhatsApp|Telegram|Line\/|; wv\)|MiuiBrowser|GSA\//i.test(ua);
    if (ios) showHelp('Add to Home Screen', ['Open this page in Safari.', 'Tap the Share button, then choose Add to Home Screen.']);
    else showHelp('Add to Home Screen', [
      inApp ? 'This looks like an in-app browser, which cannot add apps. Open this page in Chrome first.' : 'Tap the browser menu (the three dots), then choose Add to Home screen or Install app.',
      'If you do not see the option yet, reload the page once and try again.',
    ]);
  }

  // Back: leave an opened page, go back where you came from, or return to the top of the home page.
  const back = make('button', 'nav-back', '←');
  back.type = 'button';
  back.setAttribute('aria-label', 'Back');
  back.addEventListener('click', () => {
    let sameSite = false;
    try { sameSite = Boolean(document.referrer) && new URL(document.referrer).origin === location.origin; } catch (error) { /* no referrer */ }
    if (sameSite && history.length > 1) history.back();
    else if (!isHome) location.href = './';
    else window.scrollTo({ top: 0, behavior: 'smooth' });
  });
  topbar.prepend(back);

  const options = make('button', 'nav-options', '⋮');
  options.type = 'button';
  options.setAttribute('aria-label', 'Options');
  options.setAttribute('aria-haspopup', 'menu');
  options.setAttribute('aria-expanded', 'false');
  const menu = make('div', 'nav-menu');
  menu.hidden = true;
  menu.setAttribute('role', 'menu');
  const item = (label, action) => {
    const button = make('button', 'nav-item', label);
    button.type = 'button';
    button.setAttribute('role', 'menuitem');
    button.addEventListener('click', () => { closeMenu(); action(); });
    menu.append(button);
  };
  item('📲  Add to Home Screen', addToHomeScreen);
  item('⭐  Get Premium Signals', () => { location.href = 'premium.html'; });
  item('📈  Demo Trades', () => {
    const target = document.querySelector('#demo-section');
    if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' }); else location.href = './#demo-section';
  });
  item('💬  WhatsApp channel', () => window.open('https://whatsapp.com/channel/0029VbEyQL7BFLgODDmv0L2O', '_blank', 'noopener'));
  item('🔄  Refresh page', () => location.reload());

  function closeMenu() { menu.hidden = true; options.setAttribute('aria-expanded', 'false'); }
  options.addEventListener('click', (event) => {
    event.stopPropagation();
    menu.hidden = !menu.hidden;
    options.setAttribute('aria-expanded', String(!menu.hidden));
  });
  document.addEventListener('click', (event) => { if (!menu.contains(event.target)) closeMenu(); });
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape') closeMenu(); });
  const holder = make('div', 'nav-holder');
  holder.append(options, menu);
  (topbar.querySelector('.topbar-actions') || topbar).append(holder);
})();
