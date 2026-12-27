"""Weekly email reminder of files waiting for approval (Settings > Options).

Who, when and on/off live in the settings table; the mail server comes from the environment (SMTP_*), so its password
is never in the database or on a page. The email holds counts and a link only, never file names or titles."""
import logging, re, smtplib, ssl, threading
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from zoneinfo import ZoneInfo
from . import config, db

log = logging.getLogger('ler.reminder')
DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,250}[A-Za-z0-9])?\.[A-Za-z]{2,}")
RETRY = timedelta(minutes=30)         # after a failed send
GIVE_UP = timedelta(days=1)           # ...until this long after the first try; then the next week's turn
_wake = threading.Event()
_thread = None


def zone():
    try:
        return ZoneInfo(config.TIMEZONE)
    except Exception:
        return timezone.utc


def options():
    s = lambda k, d='': db.setting('reminder_' + k, d) or d
    return dict(on=s('on', '0') == '1', email=s('email'), day=int(s('day', '0')), time=s('time', '09:00'),
                sent=s('sent'), error=s('error'), timezone=str(zone()))


def save(on, email, day, time, site_url):
    email, time = (email or '').strip(), (time or '').strip()
    if email and not ADDRESS.fullmatch(email):
        raise ValueError('that does not look like an email address')
    if on and not email:
        raise ValueError('give an email address to turn the reminder on')
    if not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', time):
        raise ValueError('give the time as hours and minutes, like 09:00')
    if str(day) not in '0123456' or len(str(day)) != 1:
        raise ValueError('choose a day of the week')
    old = options()
    for k, v in (('on', '1' if on else '0'), ('email', email), ('day', str(day)), ('time', time), ('url', site_url)):
        db.set_setting('reminder_' + k, v)
    if (on, int(day), time) != (old['on'], old['day'], old['time']):      # a new schedule starts with its next turn
        db.set_setting('reminder_done', last_turn(int(day), time).isoformat())
        db.set_setting('reminder_error', '')
    _wake.set()


def last_turn(day, time, now=None):
    """The latest scheduled moment that is not in the future (local wall clock, returned in UTC)."""
    now = (now or datetime.now(timezone.utc)).astimezone(zone())
    h, m = map(int, time.split(':'))
    t = (now - timedelta(days=(now.weekday() - day) % 7)).replace(hour=h, minute=m, second=0, microsecond=0)
    if t > now:
        t -= timedelta(days=7)
    return t.astimezone(timezone.utc)


def pending():
    """(records on the Imports page, files in the import folder that are not processed yet)"""
    from . import importer
    return db.get().execute('SELECT count(*) FROM imports').fetchone()[0], len(importer.new_in_folder()[0])


def configured():
    return bool(config.SMTP_HOST and config.SMTP_FROM)


def send(to, subject, text):
    if not configured():
        raise ValueError('the mail server is not set (SMTP_HOST and SMTP_FROM in .env)')
    m = EmailMessage()
    m['Subject'], m['From'], m['To'], m['Date'] = subject, config.SMTP_FROM, to, formatdate()
    m['Message-ID'] = make_msgid(domain=config.SMTP_FROM.rsplit('@', 1)[-1].strip('> ') or None)
    m['Auto-Submitted'] = 'auto-generated'
    m.set_content(text)
    tls = ssl.create_default_context()
    # port 465 is encrypted from the start; STARTTLS is only for connections that begin in the clear
    implicit = config.SMTP_SECURITY == 'ssl' or (config.SMTP_PORT == 465 and config.SMTP_SECURITY != 'none')
    if implicit:
        server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=20, context=tls)
    else:
        server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20)
    with server as s:
        if not implicit and config.SMTP_SECURITY != 'none':        # any other value still encrypts
            s.starttls(context=tls)
        if config.SMTP_USER:
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
        s.send_message(m)


def send_reminder(to, imports, folder):
    n, site, url = imports + folder, db.setting('site_title', config.SITE_TITLE), db.setting('reminder_url', '')
    lines = [f'{n} file{"" if n == 1 else "s"} waiting for approval in {site}.', '']
    if imports:
        lines.append(f'- {imports} on the Imports page')
    if folder:
        lines.append(f'- {folder} in the {config.IMPORT_NAME} folder, not processed yet')
    if url:
        lines += ['', f'Review them: {url}/settings/imports']
    lines += ['', 'You get this weekly while files are waiting. Change it under Settings > Options.']
    send(to, f'{site}: {n} file{"" if n == 1 else "s"} waiting for approval', '\n'.join(lines))


def send_test():
    o = options()
    if not o['email']:
        raise ValueError('save an email address first')
    i, f = pending()
    site = db.setting('site_title', config.SITE_TITLE)
    send(o['email'], f'{site}: test email', f'The weekly reminder of {site} can reach this address.\n\nFiles waiting for approval now: {i + f}.\n')
    return o['email']


def tick(now=None):
    """Send this week's reminder if its moment has passed. Returns 'sent', 'nothing', 'failed' or None (not due)."""
    now = now or datetime.now(timezone.utc)
    o = options()
    if not o['on'] or not o['email']:
        return None
    turn = last_turn(o['day'], o['time'], now)
    if db.setting('reminder_done', '') >= turn.isoformat():
        return None
    imports, folder = pending()
    result = 'nothing'
    if imports + folder:
        try:
            send_reminder(o['email'], imports, folder)
            result = 'sent'
        except Exception as e:
            log.warning('weekly reminder not sent: %s', e)
            db.set_setting('reminder_error', f'{now.astimezone(zone()):%Y-%m-%d %H:%M}: {e}'[:300])
            if now - turn < GIVE_UP:
                return 'failed'
            db.set_setting('reminder_done', turn.isoformat())
            return 'failed'
        db.set_setting('reminder_sent', f'{now.astimezone(zone()):%Y-%m-%d %H:%M}')
    db.set_setting('reminder_done', turn.isoformat())
    db.set_setting('reminder_error', '')
    return result


def _wait_seconds(result):
    if result == 'failed':
        return RETRY.total_seconds()
    o = options()
    if not o['on']:
        return 3600
    nxt = last_turn(o['day'], o['time']) + timedelta(days=7)
    return min(max((nxt - datetime.now(timezone.utc)).total_seconds() + 1, 1), 3600)    # hourly, for clock changes


def _loop():
    while True:
        _wake.clear()
        result = None
        try:
            result = tick()
            wait = _wait_seconds(result)
        except Exception:
            log.exception('weekly reminder')
            wait = 3600
        _wake.wait(wait)


def start():
    global _thread
    if not _thread or not _thread.is_alive():
        _thread = threading.Thread(target=_loop, name='reminder', daemon=True)
        _thread.start()
