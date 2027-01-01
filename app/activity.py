"""The activity log (table audit): who changed what, as a list and as figures for the settings overview."""
from datetime import date, datetime, timedelta, timezone
from . import db, reminder

PER = 200
SYSTEM = '(system)'                 # entries made by the app itself have no user
WHO = f"coalesce(nullif(user,''),'{SYSTEM}')"
PERIODS = {'24h': ('Last 24 hours', 1), '7': ('Last 7 days', 7), '30': ('Last 30 days', 30), '90': ('Last 90 days', 90), '365': ('Last 12 months', 365), 'all': ('All time', None)}
# what the actions are about; the first prefix that fits
KINDS = (('Records edited', ('edit', 'review-', 'cover', 'main-file', 'create')),
         ('Imports', ('import-', 'upload', 'contribute', 'records-from-files')),
         ('Files', ('rename-file', 'attach-', 'detach-', 'forget-missing', 'folder-numbers')),
         ('Deletions', ('delete', 'bulk-delete', 'bin-', 'empty-bin')),
         ('Authors, themes, tags', ('authors-', 'theme-', 'tag-')),
         ('Share links', ('share-',)))
OTHER = 'Users and system'


def users():
    return [r[0] for r in db.get().execute(f'SELECT DISTINCT {WHO} w FROM audit ORDER BY w COLLATE NOCASE')]


def rows(user='', page=1):
    """One page of the log, newest first, and how many entries there are; for one user when given."""
    con, where = db.get(), f"?='' OR {WHO}=?"
    return (con.execute(f'SELECT *, {WHO} who FROM audit WHERE {where} ORDER BY id DESC LIMIT {PER} OFFSET ?', (user, user, (page - 1) * PER)).fetchall(),
            con.execute(f'SELECT count(*) FROM audit WHERE {where}', (user, user)).fetchone()[0])


def kind(action):
    return next((k for k, starts in KINDS if (action or '').startswith(starts)), OTHER)


def _start(d, step):
    """The first day of the week, month or year that d is in; an hour or a day stays as it is."""
    return d if step in ('hour', 'day') else d - timedelta(days=d.weekday()) if step == 'week' else d.replace(day=1) if step == 'month' else d.replace(month=1, day=1)


def _next(d, step):
    if step == 'hour':
        return d + timedelta(hours=1)
    return d + timedelta(days=1 if step == 'day' else 7) if step in ('day', 'week') else _start(d + timedelta(days=32 if step == 'month' else 370), step)


def _label(d, step):
    if step == 'hour':      # the log is in UTC, the clock on the wall is not
        d = d.astimezone(reminder.zone())
        return f'{d.day} {d:%b}, {d:%H:%M}', f'{d:%H:%M}'
    return (f'{d.day} {d:%b %Y}' if step == 'day' else f'Week of {d.day} {d:%b %Y}' if step == 'week' else f'{d:%B %Y}' if step == 'month' else str(d.year),
            f'{d.day} {d:%b}' if step in ('day', 'week') else f'{d:%b %Y}' if step == 'month' else str(d.year))


def _top(n):
    """A round number at or above n for the top of the axis, which can be halved."""
    size = 1
    while True:
        for m in (2, 4, 6, 10):
            if m * size >= n:
                return m * size
        size *= 10


def summary(period, user='', now=None, own=None):
    """Changes over time, by kind and by user, in a period and for everyone or one user. `own`: only what this user did,
    with nothing about the others, for those who may not see everyone's activity."""
    user = user if own is None else own
    period = period if period in PERIODS else '30'
    con, now = db.get(), now or datetime.now(timezone.utc)
    today = now.date()
    first = con.execute(f"SELECT min(at) FROM audit WHERE ?='' OR {WHO}=?", (user, user)).fetchone()[0]
    days = PERIODS[period][1]
    since = today - timedelta(days=days - 1) if days else min(date.fromisoformat(first[:10]), today) if first else today
    span = (today - since).days + 1
    step = 'day' if span <= 31 else 'week' if span <= 190 else 'month' if span <= 1100 else 'year'
    if period == '24h':     # the hour that is running and the 23 before it
        step, today = 'hour', now.replace(minute=0, second=0, microsecond=0)
        since = today - timedelta(hours=23)
    elif period == '365':     # twelve whole months
        since = _start(today, 'month').replace(year=today.year - 1)
        since = _next(since, 'month')
    elif step != 'day':
        since = _start(since, step)
    by_day, by_kind, by_user = {}, {}, {}
    for at, action, who, n in con.execute(f"SELECT substr(at,1,{13 if step == 'hour' else 10}), action, {WHO}, count(*) FROM audit WHERE at>=? AND (?='' OR {WHO}=?) GROUP BY 1,2,3",
                                           (since.isoformat()[:13], user, user)):
        d = datetime.fromisoformat(at + ':00+00:00') if step == 'hour' else _start(date.fromisoformat(at), step)
        by_day[d] = by_day.get(d, 0) + n
        by_kind[kind(action)] = by_kind.get(kind(action), 0) + n
        by_user[who] = by_user.get(who, 0) + n
    bars, d = [], since
    while d <= today:
        long, short = _label(d, step)
        bars.append(dict(label=long, short=short, n=by_day.get(d, 0)))
        d = _next(d, step)
    every = max(1, -(-len(bars) // 6))      # about six dates along the axis
    for i, b in enumerate(bars):
        b['tick'] = i % every == 0
    order = lambda d: sorted(d.items(), key=lambda x: (-x[1], x[0].lower()))
    return dict(period=period, periods=[(k, v[0]) for k, v in PERIODS.items()], user=user, own=own is not None, users=users() if own is None else [], total=sum(by_kind.values()),
                step=step, bars=bars, top=_top(max([b['n'] for b in bars] + [1])), kinds=order(by_kind), people=order(by_user))
