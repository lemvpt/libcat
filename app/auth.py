"""Local accounts: argon2 password hashes, server-side sessions, CSRF tokens, login rate limit."""
import hashlib, secrets
from datetime import datetime, timedelta, timezone
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from fastapi import Request
from . import config, db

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
    if role not in ('admin', 'reader'):
        raise ValueError('role must be admin or reader')
    with db.tx() as c:
        c.execute('INSERT INTO users(username,pw_hash,role,created_at) VALUES (?,?,?,?)',
                  (username, hash_pw(password), role, now()))


def set_password(user_id, password):
    with db.tx() as c:
        c.execute('UPDATE users SET pw_hash=? WHERE id=?', (hash_pw(password), user_id))
