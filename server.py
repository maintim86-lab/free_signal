#!/usr/bin/env python3
"""Free Signal server: serves the site plus a small JSON API. Stdlib only.
Run:  python server.py   then open http://localhost:8000
"""
import contextlib, hashlib, hmac, json, os, re, secrets, signal, sqlite3, subprocess, sys, threading, time, traceback
import urllib.error, urllib.request
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import agent_store

# ---- Settings (override with environment variables) ----
ADMIN_PHONE = os.environ.get("ADMIN_PHONE", "+254700000000")  # <- set YOUR admin phone number
ADMIN_PASSWORD = (os.environ.get("ADMIN_PASSWORD") or "").strip()  # set this in your host's environment variables
if not ADMIN_PASSWORD:
    ADMIN_PASSWORD = secrets.token_urlsafe(9)
    print(f"WARNING: ADMIN_PASSWORD is not set. Temporary admin password for this run: {ADMIN_PASSWORD}")
    print("Set ADMIN_PASSWORD in your host's variables to choose your own.")
COUNTRY_CODE = os.environ.get("COUNTRY_CODE", "254")  # so "0712..." becomes "+254712..."
HOST, PORT = os.environ.get("HOST", "0.0.0.0"), int(os.environ.get("PORT", "8000"))

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("DB_PATH", os.path.join(HERE, "freesignal.db"))
try:
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    open(DB, "a").close()
except OSError as exc:
    print(f"WARNING: cannot use DB_PATH={DB} ({exc}). Using a local file; data is lost on redeploy.")
    DB = os.path.join(HERE, "freesignal.db")
TYPES = {".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg", ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
FILES = {"index.html", "app.js", "posts.js", "styles.css", "extras.css",
         "login.html", "auth.js", "admin.html", "admin.js", "logo-mark.png", "logo-full.jpg",
         "admin-agent.js", "agent.js", "cms.js", "generator.js", "liquidations.js", "data/posts.json"}
# The agent lives in bot.py. It runs next to the website and these paths are passed on to it.
BOT_PORT = int(os.environ.get("BOT_PORT", "8799"))
AGENT_GET = ("/health", "/status", "/votes", "/diagnose")
AGENT_POST = ("/generate", "/publish", "/vote")
KINDS = ("signal", "blog", "update")
BTC_ENABLED = os.environ.get("BTC_SIGNAL", "1") != "0"
BTC_REFRESH = int(os.environ.get("BTC_REFRESH_SECONDS", "3600"))
BTC_STATE = {"enabled": BTC_ENABLED, "error": None}
FAILS = {}


@contextlib.contextmanager
def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000).hex()


def check_pw(pw, stored):
    salt, h = stored.split(":")
    calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()
    return hmac.compare_digest(calc, h)


def norm_phone(p):
    p = re.sub(r"[\s\-()]", "", str(p or ""))
    if p.startswith("00"):
        p = "+" + p[2:]
    if p.startswith("0"):
        p = "+" + COUNTRY_CODE + p[1:]
    elif not p.startswith("+"):
        p = "+" + p
    return p if re.fullmatch(r"\+\d{8,15}", p) else None


def throttled(key):
    now = time.time()
    FAILS[key] = [t for t in FAILS.get(key, []) if now - t < 300]
    return len(FAILS[key]) >= 8


def init():
    phone = norm_phone(ADMIN_PHONE)
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, phone TEXT UNIQUE, pw TEXT,
            role TEXT DEFAULT 'user', created INTEGER);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, expires INTEGER);
        CREATE TABLE IF NOT EXISTS btc_signal(id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT, updated INTEGER);
        CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, kind TEXT, title TEXT, body TEXT,
            coin TEXT, direction TEXT, entry TEXT, sl TEXT, tp1 TEXT, tp2 TEXT, created INTEGER);
        """)
        # The admin account always matches ADMIN_PHONE / ADMIN_PASSWORD (re-synced at every start).
        c.execute("UPDATE users SET role='user' WHERE role='admin' AND phone!=?", (phone,))
        c.execute("""INSERT INTO users(phone,pw,role,created) VALUES(?,?,'admin',?)
                     ON CONFLICT(phone) DO UPDATE SET pw=excluded.pw, role='admin'""",
                  (phone, hash_pw(ADMIN_PASSWORD), int(time.time())))


def run_btc_agent():
    """Run btc_agent.py in a child process so a crash or out-of-memory kill cannot take the website down."""
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join(HERE, "btc_agent.py")], capture_output=True, text=True,
            timeout=900, cwd=HERE, preexec_fn=(lambda: os.nice(10)) if hasattr(os, "nice") else None)
    except subprocess.TimeoutExpired:
        raise RuntimeError("The BTC agent timed out.")
    lines = proc.stdout.strip().splitlines()
    try:
        data = json.loads(lines[-1]) if lines else None
    except ValueError:
        data = None
    if proc.returncode == 0 and isinstance(data, dict) and "error" not in data:
        return data
    if proc.returncode < 0:
        raise RuntimeError("The BTC agent was stopped, probably out of memory. Try a bigger plan or set BTC_SIGNAL=0.")
    err = proc.stderr.strip().splitlines()
    raise RuntimeError((data or {}).get("error") or (err[-1] if err else "The BTC agent exited without output."))


def btc_worker():
    while True:
        wait = BTC_REFRESH
        try:
            data = run_btc_agent()
            with db() as c:
                c.execute("""INSERT INTO btc_signal(id, data, updated) VALUES(1, ?, ?)
                             ON CONFLICT(id) DO UPDATE SET data=excluded.data, updated=excluded.updated""",
                          (json.dumps(data), int(time.time())))
            BTC_STATE["error"] = None
        except Exception as exc:
            BTC_STATE["error"] = str(exc)[:300] or "The BTC signal could not be refreshed."
            print("BTC refresh failed:", BTC_STATE["error"])
            wait = min(BTC_REFRESH, 120)  # retry soon instead of waiting a full hour
        time.sleep(wait)


def bot_worker():
    """Run the Telegram bot and its agent API, and restart it if it stops."""
    while True:
        proc = subprocess.Popen([sys.executable, os.path.join(HERE, "bot.py")], cwd=HERE,
                                env={**os.environ, "PORT": str(BOT_PORT), "AGENT_API": "1"})
        print(f"The bot stopped (exit code {proc.wait()}). Restarting in 30 seconds.")
        time.sleep(30)


def agent_signals():
    """Signals saved by the bot on this server, plus the ones committed to the repository."""
    try:
        posts = [agent_store.to_post(row) for row in agent_store.recent_signals(200)]
    except sqlite3.Error:
        posts = []  # the bot has not created its table (yet)
    try:
        with open(os.path.join(HERE, "data", "agent-signals.json"), encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = []
    ids = {p["id"] for p in posts}
    return sorted(posts + [p for p in saved if p.get("id") not in ids],
                  key=lambda p: p.get("created", 0), reverse=True)[:200]


class Handler(BaseHTTPRequestHandler):
    server_version = "FreeSignal"

    def log_message(self, *args):
        pass

    def send(self, code, data=None, ctype="application/json", headers=()):
        body = data if isinstance(data, bytes) else json.dumps(data if data is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def ip(self):
        # Behind a host's proxy every visitor shares one socket IP, so use the address the proxy appended.
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[-1].strip() or self.client_address[0]

    def _safe(self, fn):
        try:
            fn()
        except Exception:
            traceback.print_exc()
            try:
                self.send(500, {"error": "Server error. Check the server logs."})
            except Exception:
                pass

    def do_GET(self):
        self._safe(self._get)

    def do_POST(self):
        self._safe(self._post)

    def do_DELETE(self):
        self._safe(self._delete)

    def do_OPTIONS(self):
        self._safe(self._proxy)

    def _proxy(self):
        headers = {k: self.headers[k] for k in ("Content-Type", "Authorization", "Origin") if self.headers.get(k)}
        # A request from this site is not cross-origin, so SITE_ORIGIN must not reject it.
        if urlsplit(headers.get("Origin", "")).netloc == self.headers.get("Host"):
            del headers["Origin"]
        headers["X-Forwarded-For"] = self.ip()
        body = None
        if self.command == "POST":
            n = int(self.headers.get("Content-Length", 0))
            if not 0 <= n <= 2000:
                return self.send(400, {"error": "Bad request."})
            body = self.rfile.read(n)
        req = urllib.request.Request(f"http://127.0.0.1:{BOT_PORT}{self.path}", body, headers, method=self.command)
        try:
            try:
                res = urllib.request.urlopen(req, timeout=60)
            except urllib.error.HTTPError as exc:
                res = exc
            with res:
                cors = [(k, v) for k, v in res.headers.items() if k.lower().startswith("access-control-")]
                return self.send(res.status, res.read(), headers=cors)
        except OSError:
            return self.send(503, {"error": "The agent is not running. Check TELEGRAM_BOT_TOKEN and the server logs."})

    def do_HEAD(self):
        self.send(200, b"", "text/plain")

    def token(self):
        m = cookies.SimpleCookie(self.headers.get("Cookie", "")).get("sid")
        return m.value if m else None

    def user(self):
        t = self.token()
        if not t:
            return None
        with db() as c:
            return c.execute("""SELECT u.id, u.phone, u.role FROM sessions s JOIN users u ON u.id=s.user_id
                                WHERE s.token=? AND s.expires>?""", (t, int(time.time()))).fetchone()

    def admin(self):
        u = self.user()
        if not u or u["role"] != "admin":
            self.send(403, {"error": "Admin only."})
            return None
        return u

    def json_body(self):
        # Requiring a JSON content type also blocks cross-site form posts.
        if "application/json" not in self.headers.get("Content-Type", ""):
            return None
        try:
            n = int(self.headers.get("Content-Length", 0))
            d = json.loads(self.rfile.read(n) or b"{}") if n <= 20000 else None
            return d if isinstance(d, dict) else None
        except ValueError:
            return None

    def _get(self):
        path = self.path.split("?")[0]
        if path in AGENT_GET:
            return self._proxy()
        if path == "/data/agent-signals.json":
            return self.send(200, agent_signals())
        if path == "/api/me":
            u = self.user()
            return self.send(200, {"user": {"phone": u["phone"], "role": u["role"]} if u else None})
        if path == "/api/health":
            with db() as c:
                c.execute("SELECT 1 FROM users LIMIT 1").fetchall()
            return self.send(200, {"ok": True})
        if path == "/api/btc":
            with db() as c:
                r = c.execute("SELECT data, updated FROM btc_signal WHERE id=1").fetchone()
            return self.send(200, {"signal": json.loads(r["data"]) if r else None,
                                   "updated": r["updated"] if r else None,
                                   "enabled": BTC_STATE["enabled"],
                                   "error": BTC_STATE["error"]})
        if path == "/api/posts":
            with db() as c:
                rows = c.execute("SELECT * FROM posts ORDER BY id DESC LIMIT 100").fetchall()
            return self.send(200, {"posts": [dict(r) for r in rows]})
        name = "index.html" if path == "/" else path.lstrip("/")
        if (name in FILES or re.fullmatch(r"data/img/[\w-]+\.(png|jpg)", name)) and os.path.isfile(os.path.join(HERE, name)):
            with open(os.path.join(HERE, name), "rb") as f:
                return self.send(200, f.read(), TYPES[os.path.splitext(name)[1]])
        self.send(404, {"error": "Not found"})

    def _post(self):
        path = self.path.split("?")[0]
        if path in AGENT_POST:
            return self._proxy()
        d = self.json_body()
        if d is None:
            return self.send(400, {"error": "Bad request."})

        if path == "/api/register":
            phone, pw = norm_phone(d.get("phone")), str(d.get("password", "")).strip()
            if not phone:
                return self.send(400, {"error": "Enter a valid phone number."})
            if len(pw) < 8:
                return self.send(400, {"error": "Password must be at least 8 characters."})
            try:
                with db() as c:
                    c.execute("INSERT INTO users(phone,pw,created) VALUES(?,?,?)",
                              (phone, hash_pw(pw), int(time.time())))
            except sqlite3.IntegrityError:
                return self.send(409, {"error": "That phone number is already registered."})
            return self.send(201, {"ok": True})

        if path == "/api/login":
            phone, pw = norm_phone(d.get("phone")), str(d.get("password", "")).strip()
            key = (self.ip(), phone)
            if throttled(key):
                return self.send(429, {"error": "Too many attempts. Try again in a few minutes."})
            with db() as c:
                r = c.execute("SELECT * FROM users WHERE phone=?", (phone,)).fetchone() if phone else None
                if not r or not check_pw(pw, r["pw"]):
                    FAILS.setdefault(key, []).append(time.time())
                    return self.send(401, {"error": "Wrong phone number or password."})
                tok = secrets.token_urlsafe(32)
                c.execute("INSERT INTO sessions VALUES(?,?,?)", (tok, r["id"], int(time.time()) + 7 * 86400))
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            cookie = f"sid={tok}; HttpOnly; SameSite=Lax; Path=/; Max-Age={7 * 86400}{secure}"
            return self.send(200, {"user": {"phone": r["phone"], "role": r["role"]}}, headers=[("Set-Cookie", cookie)])

        if path == "/api/admin-login":
            key = (self.ip(), "admin")
            if throttled(key):
                return self.send(429, {"error": "Too many attempts. Try again in a few minutes."})
            if not hmac.compare_digest(str(d.get("password", "")).strip().encode(), ADMIN_PASSWORD.encode()):
                FAILS.setdefault(key, []).append(time.time())
                return self.send(401, {"error": "Wrong password."})
            FAILS.pop(key, None)
            with db() as c:
                r = c.execute("SELECT * FROM users WHERE role='admin'").fetchone()
                tok = secrets.token_urlsafe(32)
                c.execute("INSERT INTO sessions VALUES(?,?,?)", (tok, r["id"], int(time.time()) + 7 * 86400))
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            cookie = f"sid={tok}; HttpOnly; SameSite=Lax; Path=/; Max-Age={7 * 86400}{secure}"
            return self.send(200, {"user": {"phone": r["phone"], "role": "admin"}}, headers=[("Set-Cookie", cookie)])

        if path == "/api/logout":
            t = self.token()
            if t:
                with db() as c:
                    c.execute("DELETE FROM sessions WHERE token=?", (t,))
            return self.send(200, {"ok": True}, headers=[("Set-Cookie", "sid=; HttpOnly; Path=/; Max-Age=0")])

        if path == "/api/posts":
            if not self.admin():
                return
            kind = d.get("kind")
            title = str(d.get("title", "")).strip()[:120]
            if kind not in KINDS or not title:
                return self.send(400, {"error": "Choose a type and enter a title."})
            f = lambda k, n=30: str(d.get(k, "")).strip()[:n] if kind == "signal" else ""
            direction = f("direction") if f("direction") in ("long", "short") else ""
            with db() as c:
                cur = c.execute("""INSERT INTO posts(kind,title,body,coin,direction,entry,sl,tp1,tp2,created)
                                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                (kind, title, str(d.get("body", "")).strip()[:5000], f("coin").upper(), direction,
                                 f("entry"), f("sl"), f("tp1"), f("tp2"), int(time.time())))
            return self.send(201, {"id": cur.lastrowid})

        self.send(404, {"error": "Not found"})

    def _delete(self):
        m = re.fullmatch(r"/api/posts/(\d+)", self.path.split("?")[0])
        if not m or "application/json" not in self.headers.get("Content-Type", ""):
            return self.send(400, {"error": "Bad request."})
        if not self.admin():
            return
        with db() as c:
            c.execute("DELETE FROM posts WHERE id=?", (int(m.group(1)),))
        self.send(200, {"ok": True})


if __name__ == "__main__":
    init()
    if BTC_ENABLED:
        threading.Thread(target=btc_worker, daemon=True).start()
    if os.environ.get("TELEGRAM_BOT_TOKEN", "").strip():
        threading.Thread(target=bot_worker, daemon=True).start()
    else:
        print("WARNING: TELEGRAM_BOT_TOKEN is not set, so the bot and the signal agent are off.")
    signal.signal(signal.SIGTERM, lambda *args: sys.exit(0))
    print(f"Free Signal running on http://localhost:{PORT}  (admin phone: {norm_phone(ADMIN_PHONE)}, data: {DB})")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    
