"""Contributor accounts, the options groups and the weekly reminder, against a DEV instance on a throwaway library copy.
python tests/contributor.py URL ADMIN PASSWORD DB_PATH LIBRARY_ROOT
Run it with the server's environment (DATA_DIR, LIBRARY_ROOT, SMTP_*): the reminder part imports the app. No email is
sent by this script itself; mail goes through a stub."""
import http.cookiejar, json, os, re, secrets, sqlite3, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

base, user, pw, dbp, lib = sys.argv[1].rstrip('/'), *sys.argv[2:6]
assert 'scratchpad' in lib or 'test' in lib, 'refusing: LIBRARY_ROOT does not look like a test copy'
con = sqlite3.connect(dbp); con.row_factory = sqlite3.Row
one = lambda q, *a: con.execute(q, a).fetchone()
fails, tag = [], secrets.token_hex(3)
imp_dir = os.path.join(lib, '_IMPORT')


def check(name, cond, info=''):
    print('ok  ' if cond else 'FAIL', name, info if not cond else '')
    if not cond:
        fails.append(name)


class Client:
    def __init__(self, name, password):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ''
        self.post('/login', username=name, password=password, next='/')
        m = re.search(r'name="csrf" value="([^"]+)"', self.get('/')[1])
        self.csrf = m.group(1) if m else ''

    def _open(self, r):
        try:
            x = self.op.open(r); return x.status, x.read().decode('utf-8', 'replace'), x.geturl()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode('utf-8', 'replace'), r.full_url

    def get(self, path):
        return self._open(urllib.request.Request(base + path))

    def post(self, path, **f):
        return self._open(urllib.request.Request(base + path, data=urllib.parse.urlencode({'csrf': self.csrf, **f}).encode()))

    def raw(self, path, body, kind='application/json'):
        return self._open(urllib.request.Request(base + path, data=body, headers={'X-CSRF': self.csrf, 'Content-Type': kind}))

    def begin(self, name, data):
        c, b, _ = self.raw('/upload/start', json.dumps({'name': name, 'size': len(data)}).encode())
        return c, json.loads(b).get('id') if c == 200 else b

    def upload(self, name, data):
        c, uid = self.begin(name, data)
        if c != 200:
            return c, uid
        self.raw(f'/upload/{uid}/chunk?offset=0', data, 'application/octet-stream')
        c, b, _ = self.raw(f'/upload/{uid}/finish', b'{}')
        return c, json.loads(b) if c == 200 else b


admin = Client(user, pw)
names, pws = {r: f't{r[:4]}{tag}' for r in ('contributor', 'reader')}, {r: secrets.token_hex(9) for r in ('contributor', 'reader')}
for r in names:
    admin.post('/settings/users', action='add', username=names[r], password=pws[r], role=r)
check('contributor role stored', one('SELECT role FROM users WHERE username=?', names['contributor'])[0] == 'contributor')
uid = one('SELECT id FROM users WHERE username=?', names['reader'])[0]
admin.post('/settings/users', action='role', id=uid, role='owner')
check('unknown role refused', one('SELECT role FROM users WHERE id=?', uid)[0] == 'reader')
con_, rd = Client(names['contributor'], pws['contributor']), Client(names['reader'], pws['reader'])

# what each one sees
home = con_.get('/')[1]
check('contributor: add icon, no settings icon', 'href="/add"' in home and 'href="/settings"' not in home)
check('reader: neither icon', 'href="/add"' not in rd.get('/')[1] and 'href="/settings"' not in rd.get('/')[1])
c, page, _ = con_.get('/add')
check('contributor: only Add files', c == 200 and 'class="drop"' in page and 'Import folder' not in page and 'Empty record' not in page and '/settings' not in page)
check('reader: no add page', rd.get('/add')[0] == 403)
check('admin: /add leads to Add records', admin.get('/add')[2].endswith('/settings/catalog'))
hid = one("SELECT id FROM works WHERE visibility='hidden' LIMIT 1")
check('contributor: hidden record not found', not hid or con_.get(f'/w/{hid[0]}')[0] == 404)
pub = one("SELECT id FROM works WHERE visibility='public' LIMIT 1")[0]
check('contributor: same record page as a reader', 'edit=1' not in con_.get(f'/w/{pub}')[1] and con_.get(f'/w/{pub}')[0] == 200)

# nothing else is reachable: every settings address, read from the app's own routes
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import main, reminder
paths = [(m, re.sub(r'\{[^}]+\}', '1', r.path)) for r in main.app.routes for m in (getattr(r, 'methods', None) or ())
         if r.path.startswith('/settings') and m in ('GET', 'POST')]
bad = [(m, p) for m, p in paths if (con_.get(p) if m == 'GET' else con_.post(p))[0] not in (403, 422)]
check(f'contributor: {len(paths)} settings routes refused', not bad, bad)
bad = [p for p in ('/new', f'/w/{pub}', f'/w/{pub}/files', '/export/files.csv') if (con_.get(p) if 'export' in p else con_.post(p, title='x', type='book'))[0] not in (403, 422)]
check('contributor: no editing, no file list export', not bad, bad)

# sending files
fname = f'Testauthor - 2020 - Quillwort Notes {tag}.txt'
body = (f'Quillwort notes {tag}. ' * 40).encode()
c, d = con_.upload(fname, body)
check('contributor upload accepted, no record number given', (c, d) == (200, {'submitted': True}), (c, d))
want = f"{names['contributor']} - {fname}"
check('file in _IMPORT with the username in front', os.path.isfile(os.path.join(imp_dir, want)), os.listdir(imp_dir))
check('no leftovers', not [x for x in os.listdir(imp_dir) if x.endswith('.part')])
c, _ = con_.upload(fname, body + b'second')
check('same name again: kept beside, not overwritten', c == 200 and open(os.path.join(imp_dir, want), 'rb').read() == body
      and len([x for x in os.listdir(imp_dir) if tag in x]) == 2, os.listdir(imp_dir))
long = 'ç' * 170 + '.txt'
check('very long name fits', con_.upload(long, b'long ' + tag.encode())[0] == 200)
check('programs refused', con_.begin('x.exe', b'1')[0] == 400)
check('path in a name is dropped', con_.upload(f'../../evil {tag}.txt', b'evil ' + tag.encode())[0] == 200 and os.path.isfile(os.path.join(imp_dir, f"{names['contributor']} - evil {tag}.txt")))
check('reader upload refused', rd.begin('a.txt', b'1')[0] == 403)
_, up = admin.begin('a.txt', b'123')
check("another's upload refused", {con_.raw(f'/upload/{up}/{x}', b'123')[0] for x in ('chunk', 'finish', 'cancel')} == {403})
check('own cancel works', admin.raw(f'/upload/{up}/cancel', b'{}')[0] == 200)
check('unknown upload id: 404', con_.raw('/upload/zz/finish', b'{}')[0] == 404)

for _ in range(90):
    rows = con.execute('SELECT * FROM imports WHERE created_by=?', (names['contributor'],)).fetchall()
    if len(rows) == 4 and all(r['state'] in ('ready', 'error', 'refused') for r in rows):
        break
    time.sleep(1)
first = [r for r in rows if r['orig_name'] == fname][0]
w = one('SELECT * FROM works WHERE id=?', first['work_id'])
check('analysis ignores the prefix', 'Testauthor' in w['authors'] and w['title'].startswith('Quillwort'), dict(w))
check('record is pending, invisible to the contributor', w['visibility'] == 'pending' and con_.get(f"/w/{w['id']}")[0] == 404)
check('Imports says who sent it', f"sent by {names['contributor']}" in admin.get('/settings/imports')[1])
admin.post('/settings/imports', action='folder')
check('processing the folder does not queue them twice', one('SELECT count(*) FROM imports WHERE created_by=?', names['contributor'])[0] == 4)
admin.post('/settings/imports', action='approve', id=first['id'])
for _ in range(40):
    if not one('SELECT 1 FROM imports WHERE id=?', first['id']):
        break
    time.sleep(.5)
f = one('SELECT f.path FROM files f JOIN work_files x ON x.file_id=f.id WHERE x.work_id=?', w['id'])
check('approved: in its folder, no prefix, visible', not f[0].startswith('_IMPORT') and names['contributor'] not in f[0] and con_.get(f"/w/{w['id']}")[0] == 200, f[0])

# options
c, page, _ = admin.get('/settings/options')
check('options: two groups', '>General<' in page and '>Weekly reminder<' in page)
opt = lambda **k: admin.post('/settings/options/reminder', **{'on': '1', 'email': 'someone@example.com', 'day': '2', 'time': '08:30', **k})
check('bad address refused', 'err=1' in opt(email='nobody')[2] and 'err=1' in opt(email='a@example.com\nBcc: b@example.com')[2])
check('on without address refused', 'err=1' in opt(email='')[2])
check('bad time and day refused', 'err=1' in opt(time='25:00')[2] and 'err=1' in opt(day='9')[2])
check('reminder saved', 'err=1' not in opt()[2])
o = reminder.options()
check('options kept', (o['on'], o['email'], o['day'], o['time']) == (True, 'someone@example.com', 2, '08:30'), o)

# encryption: which connection is made, and STARTTLS only on one that begins in the clear
from app import config
class Fake:
    def __init__(self, kind): self.kind = kind
    def __call__(self, *a, **k): calls.append(self.kind); return self
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def starttls(self, **k): calls.append('starttls')
    def login(self, *a): calls.append('login')
    def send_message(self, m): calls.append('send')
kept = reminder.smtplib, config.SMTP_SECURITY, config.SMTP_PORT, config.SMTP_USER, config.SMTP_HOST, config.SMTP_FROM
reminder.smtplib = type('S', (), {'SMTP': Fake('plain'), 'SMTP_SSL': Fake('ssl')})
config.SMTP_USER, config.SMTP_HOST, config.SMTP_FROM = 'u', 'h', 'a@example.com'
for sec, port, want in (('ssl', 465, ['ssl']), ('tls', 465, ['ssl']), ('starttls', 587, ['plain', 'starttls']), ('tls', 587, ['plain', 'starttls']), ('none', 25, ['plain'])):
    calls = []; config.SMTP_SECURITY, config.SMTP_PORT = sec, port
    reminder.send('b@example.com', 's', 't')
    check(f'mail: {sec} on {port}', calls == want + ['login', 'send'], calls)
reminder.smtplib, config.SMTP_SECURITY, config.SMTP_PORT, config.SMTP_USER, config.SMTP_HOST, config.SMTP_FROM = kept

# the schedule (mail stubbed)
sent = []
reminder.send = lambda to, subject, text: sent.append((to, subject, text))
check('not due right after saving', reminder.tick() is None)
turn = reminder.last_turn(2, '08:30') + timedelta(days=7)
loc = turn.astimezone(reminder.zone())
check('turn is Wednesday 08:30 local', (loc.weekday(), loc.hour, loc.minute) == (2, 8, 30), loc)
S = datetime(2026, 7, 8, 12, tzinfo=timezone.utc)
check('summer time respected', reminder.last_turn(2, '08:30', S).hour == (7 if str(reminder.zone()) == 'Europe/Lisbon' else 8))
check('a minute early: nothing', reminder.tick(turn - timedelta(minutes=1)) is None)
check('due: sent once', reminder.tick(turn + timedelta(seconds=1)) == 'sent' and reminder.tick(turn + timedelta(hours=5)) is None and len(sent) == 1)
check('counts and link, no names', re.match(r'\d+ files? waiting', sent[0][2]) and '/settings/imports' in sent[0][2] and tag not in sent[0][2], sent)
def boom(*a): raise OSError('no route')
ok_send, reminder.send = reminder.send, boom
t2 = turn + timedelta(days=7)
check('failure is retried', reminder.tick(t2) == 'failed' and 'no route' in reminder.options()['error'])
reminder.send = ok_send
check('...and then sent', reminder.tick(t2 + timedelta(minutes=30)) == 'sent' and not reminder.options()['error'])
real, reminder.pending = reminder.pending, lambda: (0, 0)
check('nothing waiting: no email', reminder.tick(t2 + timedelta(days=7)) == 'nothing' and len(sent) == 2)
reminder.pending = real
opt(on='0')
check('off: nothing', reminder.tick(t2 + timedelta(days=30)) is None)

# clean up
for r in con.execute('SELECT id FROM imports WHERE created_by=?', (names['contributor'],)).fetchall():
    admin.post('/settings/imports', action='reject', id=r[0])
for r in names:
    admin.post('/settings/users', action='delete', id=one('SELECT id FROM users WHERE username=?', names[r])[0])
print('\nFAILURES: ' + ', '.join(fails) if fails else '\nall passed')
sys.exit(1 if fails else 0)
