<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <meta name="theme-color" content="#0a1818" />
    <link rel="icon" href="logo-mark.png" />
    <title>Admin — Free Signal</title>
    <link rel="stylesheet" href="styles.css" />
    <link rel="stylesheet" href="extras.css" />
    <script src="posts.js" defer></script>
    <script src="admin.js" defer></script>
  </head>
  <body>
    <div class="page-shell">
      <header class="topbar">
        <a class="brand" href="./" aria-label="Free Signal home">
          <img class="brand-logo" src="logo-mark.png" alt="" />
          <span>free<span class="brand-accent">signal</span></span>
        </a>
        <div class="topbar-actions">
          <a class="nav-link" href="./">View site</a>
          <button class="link-btn" type="button" id="logout">Log out</button>
        </div>
      </header>
      <main>
        <section class="panel auth-card" id="gate" hidden>
          <h1>✍️ Admin portal</h1>
          <form id="gate-form" novalidate>
            <label>Admin password
              <input id="admin-pw" type="password" autocomplete="current-password" required />
            </label>
            <p class="form-msg" id="gate-msg" role="alert"></p>
            <button class="btn" type="submit">Enter</button>
          </form>
        </section>
        <div id="dash" hidden>
        <section class="panel">
          <h2>Post an update</h2>
          <form id="post-form" novalidate>
            <label>Type
              <select id="kind">
                <option value="signal">Signal</option>
                <option value="blog">Blog</option>
                <option value="update">Update</option>
              </select>
            </label>
            <label>Title <input id="title" maxlength="120" required /></label>
            <div id="signal-fields" class="grid-fields">
              <label>Coin <input id="coin" placeholder="BTC" maxlength="12" /></label>
              <label>Direction
                <select id="direction"><option value="long">Long</option><option value="short">Short</option></select>
              </label>
              <label>Entry <input id="entry" inputmode="decimal" /></label>
              <label>Stop loss <input id="sl" inputmode="decimal" /></label>
              <label>TP1 <input id="tp1" inputmode="decimal" /></label>
              <label>TP2 <input id="tp2" inputmode="decimal" /></label>
            </div>
            <label>Message <textarea id="body" rows="5" maxlength="5000"></textarea></label>
            <p class="form-msg" id="post-msg" role="status"></p>
            <button class="btn" type="submit">Publish</button>
          </form>
        </section>
        <section class="panel">
          <h2>Published posts</h2>
          <div class="feed" id="post-list"></div>
        </section>
      </div>
      </main>
    </div>
  </body>
</html>
  
