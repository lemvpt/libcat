"""Local accounts: argon2 password hashes, server-side sessions, CSRF tokens, login rate limit."""
import hashlib, logging, re, secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from fastapi import Request
from . import access, config, db

ph = PasswordHasher()
COOKIE = 'ler_session'
MIN_PW = 10


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _h(token):
    return hashlib.sha256(token.encode()).hexdigest()


def hash_pw(pw):
    if len(pw) < MIN_PW:
        raise ValueError(f'password must have at least {MIN_PW} characters')
    return ph.hash(pw)


def client_ip(request: Request):
    # Cloudflare tunnel sets CF-Connecting-IP; the app only listens on 127.0.0.1 so the header can be trusted.
    return request.headers.get('cf-connecting-ip') or (request.client.host if request.client else '')


def too_many_fails(username, ip):
    since = (datetime.now(timezone.utc) - timedelta(minutes=config.LOGIN_WINDOW_MIN)).strftime('%Y-%m-%dT%H:%M:%SZ')
    con = db.get()
    by_pair = con.execute('SELECT count(*) FROM login_attempts WHERE ok=0 AND at>? AND username=? AND ip=?',
                          (since, username.lower(), ip)).fetchone()[0]
    by_ip = con.execute('SELECT count(*) FROM login_attempts WHERE ok=0 AND at>? AND ip=?', (since, ip)).fetchone()[0]
    return by_pair >= config.LOGIN_MAX_FAILS or by_ip >= config.LOGIN_MAX_FAILS * 4


def login(username, password, ip, ua):
    """Returns (session token, user row) or raises ValueError with a message for the user."""
    username = (username or '').strip()
    if too_many_fails(username, ip):
        raise ValueError(f'Too many failed attempts. Try again in {config.LOGIN_WINDOW_MIN} minutes.')
    con = db.get()
    u = con.execute('SELECT * FROM users WHERE username=? AND disabled=0', (username,)).fetchone()
    ok = False
    if u:
        try:
            ok = ph.verify(u['pw_hash'], password or '')
        except (VerifyMismatchError, InvalidHashError):
            ok = False
    else:
        ph.hash('timing-equaliser')   # same cost whether or not the user exists
    with db.tx() as c:
        c.execute('INSERT INTO login_attempts(username,ip,at,ok) VALUES (?,?,?,?)', (username.lower(), ip, now(), int(ok)))
        c.execute("DELETE FROM login_attempts WHERE at < datetime('now','-30 days')")
    if not ok:
        raise ValueError('Wrong username or password.')
    if ph.check_needs_rehash(u['pw_hash']):
        with db.tx() as c:
            c.execute('UPDATE users SET pw_hash=? WHERE id=?', (ph.hash(password), u['id']))
    token = secrets.token_urlsafe(32)
    exp = (datetime.now(timezone.utc) + timedelta(days=config.SESSION_DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ')
    with db.tx() as c:
        c.execute('INSERT INTO sessions(token_hash,user_id,csrf,created_at,expires_at,ip,ua) VALUES (?,?,?,?,?,?,?)',
                  (_h(token), u['id'], secrets.token_urlsafe(24), now(), exp, ip, (ua or '')[:200]))
        c.execute('UPDATE users SET last_login=? WHERE id=?', (now(), u['id']))
        c.execute('DELETE FROM sessions WHERE expires_at < ?', (now(),))
    return token, u


def current(request: Request):
    """(user row, session row) or (None, None)."""
    token = request.cookies.get(COOKIE)
    if not token:
        return None, None
    con = db.get()
    s = con.execute('SELECT * FROM sessions WHERE token_hash=? AND expires_at>?', (_h(token), now())).fetchone()
    if not s:
        return None, None
    u = con.execute('SELECT * FROM users WHERE id=? AND disabled=0', (s['user_id'],)).fetchone()
    return (u, s) if u else (None, None)


def logout(request: Request):
    token = request.cookies.get(COOKIE)
    if token:
        with db.tx() as c:
            c.execute('DELETE FROM sessions WHERE token_hash=?', (_h(token),))


def end_sessions(user_id, keep_token=None):
    with db.tx() as c:
        if keep_token:
            c.execute('DELETE FROM sessions WHERE user_id=? AND token_hash<>?', (user_id, _h(keep_token)))
        else:
            c.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))


def set_cookie(resp, token):
    resp.set_cookie(COOKIE, token, max_age=config.SESSION_DAYS * 86400, httponly=True,
                    secure=config.COOKIE_SECURE, samesite='lax', path='/')




def create_user(username, password, role='reader'):
    username = username.strip()
    if not username or len(username) > 64:
        raise ValueError('invalid username')
    if role not in {p['key'] for p in access.assignable()}:
        raise ValueError('unknown profile')
    if YEAR_NAME.fullmatch(username):
        raise ValueError('four-digit names are reserved for the yearly subscription')
    with db.tx() as c:
        c.execute('INSERT INTO users(username,pw_hash,role,created_at) VALUES (?,?,?,?)',
                  (username, hash_pw(password), role, now()))


def set_password(user_id, password):
    with db.tx() as c:
        c.execute('UPDATE users SET pw_hash=? WHERE id=?', (hash_pw(password), user_id))


# ---------------------------------------------------------------- yearly subscription
# One shared reader account named after the current year ("2026"). On 1 January the old year's
# account stops working (its sessions end), the new year's account is created with a new password and
# the accounts of earlier years are deleted. What they did stays in the activity log under their name.
# The password is kept readable in the settings table so administrators can see and hand it out;
# it only opens a reader account, which cannot reach settings, editing, exports or its own password.
YEAR_NAME = re.compile(r'\d{4}')
_ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'      # no 0/o, 1/l/i
_year_checked = None
log = logging.getLogger('libcat')


def is_shared(u):
    return bool(u and u['kind'] == 'yearly')


# The login has a fixed number of downloads a day, counted together for everyone who uses it. The day changes at
# midnight in Lisbon, whatever the clock of the container says.
DAILY_DOWNLOADS = 10


def _today():
    return datetime.now(ZoneInfo('Europe/Lisbon')).strftime('%Y-%m-%d')


def downloads_left(u):
    n = db.get().execute('SELECT count(*) FROM downloads WHERE user_id=? AND day=?', (u['id'], _today())).fetchone()[0]
    return max(0, DAILY_DOWNLOADS - n)


def take_download(u):
    """Count one download; False when none is left. One statement, so requests at the same moment cannot pass the limit."""
    day = _today()
    with db.tx() as c:
        ok = c.execute('INSERT INTO downloads(user_id,day) SELECT ?,? WHERE (SELECT count(*) FROM downloads WHERE user_id=? AND day=?) < ?',
                       (u['id'], day, u['id'], day, DAILY_DOWNLOADS)).rowcount == 1
        c.execute('DELETE FROM downloads WHERE day<?', (day,))
    return ok


def set_welcomed(sess):
    """The message shown after signing in was read, in this session."""
    with db.tx() as c:
        c.execute('UPDATE sessions SET welcomed=1 WHERE token_hash=?', (sess['token_hash'],))


def this_year():
    return datetime.now().year     # container clock (UTC); midnight UTC on 1 January is also midnight in Lisbon


def new_shared_password():
    return '-'.join(''.join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(4))


def yearly_status():
    con = db.get()
    y = str(this_year())
    u = con.execute("SELECT * FROM users WHERE username=? AND kind='yearly'", (y,)).fetchone()
    return dict(enabled=db.setting('yearly_enabled') == '1', username=y, user=u,
                password=db.setting('yearly_password') if u else None, until=f'31 December {y}',
                sessions=con.execute('SELECT count(*) FROM sessions WHERE user_id=? AND expires_at>?',
                                     (u['id'], now())).fetchone()[0] if u else 0)


def is_past_year(u):
    """A yearly account of an earlier year: no longer used, so it can be deleted."""
    return is_shared(u) and bool(YEAR_NAME.fullmatch(u['username'])) and int(u['username']) < this_year()


def yearly_tick(force=False):
    """Make the yearly accounts match the year and the on/off setting. Cheap after the first call each year."""
    global _year_checked
    y = this_year()
    if _year_checked == y and not force:
        return
    _year_checked = y
    con = db.get()
    on = db.setting('yearly_enabled') == '1'
    keep = str(y) if on else None
    for o in con.execute("SELECT id, username FROM users WHERE kind='yearly' AND disabled=0").fetchall():
        if o['username'] != keep:
            with db.tx() as c:
                c.execute('UPDATE users SET disabled=1 WHERE id=?', (o['id'],))
            end_sessions(o['id'])
    if not on:
        return
    cur = con.execute('SELECT * FROM users WHERE username=?', (keep,)).fetchone()
    if cur and cur['kind'] != 'yearly':
        log.error('Yearly subscription: a normal account is already named %s; rename it to free the name.', keep)
        return
    if not cur:
        pw = new_shared_password()
        with db.tx() as c:
            c.execute("INSERT INTO users(username,pw_hash,role,created_at,kind) VALUES (?,?,'reader',?,'yearly')",
                      (keep, ph.hash(pw), now()))
            c.execute("INSERT INTO settings(key,value) VALUES ('yearly_password',?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (pw,))
            for o in c.execute("SELECT * FROM users WHERE kind='yearly'").fetchall():
                if is_past_year(o):
                    c.execute('DELETE FROM sessions WHERE user_id=?', (o['id'],))
                    c.execute('DELETE FROM users WHERE id=?', (o['id'],))
                    c.execute('INSERT INTO audit(at,user,action,target,detail) VALUES (?,?,?,?,?)',
                              (now(), '', 'user-delete', f"user:{o['id']}", f"{o['username']}, replaced by {keep}"))
        log.warning('Yearly subscription: account %s created with a new password (see Settings › Accounts).', keep)
    elif cur['disabled']:
        with db.tx() as c:
            c.execute('UPDATE users SET disabled=0 WHERE id=?', (cur['id'],))


def yearly_set(enabled):
    db.set_setting('yearly_enabled', '1' if enabled else '0')
    yearly_tick(force=True)


def yearly_new_password():
    st = yearly_status()
    if not st['user']:
        raise ValueError('the yearly subscription is off')
    pw = new_shared_password()
    with db.tx() as c:
        c.execute('UPDATE users SET pw_hash=? WHERE id=?', (ph.hash(pw), st['user']['id']))
        c.execute("INSERT INTO settings(key,value) VALUES ('yearly_password',?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (pw,))
    end_sessions(st['user']['id'])
