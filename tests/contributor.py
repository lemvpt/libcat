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
check('contributor: settings icon, no add icon', 'href="/settings"' in home and 'href="/add"' not in home)
check('reader: neither icon', 'href="/add"' not in rd.get('/')[1] and 'href="/settings"' not in rd.get('/')[1])
over = home[home.index('<h2>Overview</h2>'):]
check('contributor: overview figures on the dashboard', re.findall(r'<span>([^<]+)</span></a>', over)[:6] == ['Records', 'Files', 'For review', 'Missing', 'Unlinked', 'Dup. authors']
      and '<h2>To do</h2>' not in home and 'vis=hidden' not in home and '/settings/users' not in home, over[:900])
check('reader: no figures', '<h2>Overview</h2>' not in rd.get('/')[1])
c, page, url = con_.get('/add')
check('contributor: only Add files', c == 200 and url.endswith('/settings/catalog') and 'class="drop"' in page and 'Import folder' not in page and 'Empty record' not in page)
check('reader: no add page', rd.get('/add')[0] == 403)
check('admin: everything on Add records', all(x in admin.get('/settings/catalog')[1] for x in ('class="drop"', 'Import folder', 'Empty record')))
hid = one("SELECT id FROM works WHERE visibility='hidden' LIMIT 1")
check('contributor: hidden record not found', not hid or con_.get(f'/w/{hid[0]}')[0] == 404)
pub = one("SELECT id FROM works WHERE visibility='public' LIMIT 1")[0]
check('contributor: same record page as a reader', 'edit=1' not in con_.get(f'/w/{pub}')[1] and 'id="edit-form"' not in con_.get(f'/w/{pub}?edit=1')[1])

# which settings are reachable: every address, read from the app's own routes
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import main, reminder
OPEN = {'/settings', '/settings/imports.json', '/settings/catalog/bulk', '/settings/catalog/missing', '/settings/catalog/unlinked',
        *('/settings/' + x for x in ('catalog', 'imports', 'review', 'unlinked', 'missing', 'filetypes', 'export', 'authors', 'themes', 'tags'))}
paths = [(m, r.path) for r in main.app.routes for m in (getattr(r, 'methods', None) or ()) if r.path.startswith('/settings') and m in ('GET', 'POST')]
ask = lambda who, m, p: (who.get(p) if m == 'GET' else who.post(p))[0]
bad = [(m, p) for m, p in paths if p not in OPEN and ask(con_, m, re.sub(r'\{[^}]+\}', '1', p)) not in (403, 422)]
check('contributor: users, system, maintenance, share links and BIN refused', not bad and len(paths) > 30, bad)
bad = [(m, p) for m, p in paths if m == 'GET' and p in OPEN and ask(con_, m, p) != 200]
check('contributor: the other settings open', not bad, bad)
bad = [(m, p) for m, p in paths if ask(rd, m, re.sub(r'\{[^}]+\}', '1', p)) not in (403, 422)]
check('reader: no settings at all', not bad, bad)
nav = con_.get('/settings')[1]
check('contributor: menu without the closed pages', not re.search(r'/settings/(users|diagnostics|log|activity|options|shares|maintenance|bin)', nav) and '/settings/themes' in nav)
# the graphs: only what the contributor did, whatever the address asks for
with con:
    con.executemany("INSERT INTO audit(at,user,action,target,detail) VALUES (strftime('%Y-%m-%dT%H:%M:%SZ','now'),?,?,'work:1','x')",
                    [(names['contributor'], 'review-save'), (names['contributor'], 'tag-add'), (user, 'edit')])
mine = one('SELECT count(*) FROM audit WHERE user=?', names['contributor'])[0]
for q in ('?period=all', f'?period=all&user={user}', '?period=all&user=', '?period=all&user=(system)'):
    t = con_.get('/settings' + q)[1]; act = t[t.index('id="activity"'):]
    check(f'contributor: own activity only {q}', f'<b>{mine} changes</b>' in act and 'By kind' in act and 'By user' not in act and 'name="user"' not in act
          and '/settings/activity' not in act and user not in act, (mine, re.findall(r'<b>([\d,]+ changes?)', act)))
check('administrator: everyone', 'By user' in admin.get('/settings?period=all')[1] and names['contributor'] in admin.get('/settings?period=all')[1])
bad = [p for p in ('/new', f'/w/{pub}', f'/w/{pub}/files', f'/w/{pub}/delete', f'/w/{pub}/cover', f'/w/{pub}/main', '/share') if con_.post(p, title='x', type='book', file_id=1)[0] != 403]
check('contributor: no editing of catalog records, no sharing', not bad, bad)
check('import folder cannot be processed by a contributor', con_.post('/settings/imports', action='folder')[0] == 403)

# hidden records stay unknown to contributors, whatever page or action
def put(sql, *a):
    with con:
        return con.execute(sql, a).lastrowid
h = put("INSERT INTO works(citekey,type,title,authors,form,visibility,needs_review,notes) VALUES (?,'personal',?,?,'non-fiction','hidden',1,'')", f'h{tag}', f'Zzhidden{tag}', json.dumps([f'Zzhid{tag}, Ana Maria', f'Zzhid{tag}, Ana M.']))
hf = put("INSERT INTO files(path,name,ext,filetype,size,missing,date_added) VALUES (?,?,'pdf','pdf',1,1,'2026-01-01')", f'Personal/zzhid{tag}.pdf', f'zzhid{tag}.pdf')
put("INSERT INTO work_files(work_id,file_id,role) VALUES (?,?,'primary')", h, hf)
uf = put("INSERT INTO files(path,name,ext,filetype,size,missing,date_added) VALUES (?,?,'pdf','pdf',1,0,'2027-01-01')", f'Personal/zzfree{tag}.pdf', f'zzfree{tag}.pdf')
ht = put('INSERT INTO tags(name) VALUES (?)', f'zztag{tag}'); put('INSERT INTO work_tags VALUES (?,?)', h, ht)
seen = lambda who: {p: bool(re.search(rf'zz\w*{tag}', who.get(p)[1], re.I)) for p in
                    (f'/settings/review?q={tag}', '/settings/missing', '/settings/unlinked', '/settings/tags', f'/settings/authors?q=zzhid{tag}', '/export/files.csv', f'/settings/catalog/bulk?type=personal')}
# the filter field repeats the search itself, so look at the results only
strip = lambda who: {**seen(who), f'/settings/review?q={tag}': f'title_{h}"' in who.get(f'/settings/review?q={tag}')[1], f'/settings/authors?q=zzhid{tag}': 'name="variant"' in who.get(f'/settings/authors?q=zzhid{tag}')[1]}
check('administrator finds them all', all(strip(admin).values()), strip(admin))
check('contributor finds none', not any(strip(con_).values()), strip(con_))
con_.post('/settings/review', action='delete', w=h); con_.post('/settings/review', action='ok', w=h)
con_.post('/settings/catalog/bulk', ids=h, confirm='DELETE'); con_.post('/settings/catalog/missing', file_id=hf); con_.post('/settings/catalog/unlinked', action='bin', file=uf)
check('attaching to a hidden record refused', 'err=1' in con_.post('/settings/catalog/unlinked', action='attach', file=uf, work_id=h)[2])
check('actions on hidden records do nothing', one('SELECT needs_review FROM works WHERE id=?', h)[0] == 1 and one('SELECT 1 FROM files WHERE id=?', hf) and one('SELECT 1 FROM files WHERE id=?', uf)
      and not one('SELECT 1 FROM work_files WHERE file_id=?', uf))
pv = one("SELECT id, title FROM works WHERE visibility='public' AND needs_review=0 ORDER BY id DESC LIMIT 1")
put('UPDATE works SET needs_review=1 WHERE id=?', pv[0])
con_.post('/settings/review', action='apply', w=pv[0], set_vis='hidden')
check('a contributor cannot hide a record', one('SELECT visibility FROM works WHERE id=?', pv[0])[0] == 'public')
con_.post('/settings/review', action='ok', w=pv[0])
check('...but reviews it', one('SELECT needs_review FROM works WHERE id=?', pv[0])[0] == 0)
for q, a in (('works WHERE id=?', h), ('work_files WHERE work_id=?', h), ('work_tags WHERE work_id=?', h), ('tags WHERE id=?', ht), ('files WHERE id=?', hf), ('files WHERE id=?', uf)):
    put('DELETE FROM ' + q, a)

# sending files
fname = f'Testauthor - 2020 - Quillwort Notes {tag}.txt'
body = (f'Quillwort notes {tag}. ' * 40).encode()
c, d = con_.upload(fname, body)
check('contributor upload accepted', c == 200 and list(d) == ['work'], (c, d))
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
check('record is pending, open to the contributor, not to a reader', w['visibility'] == 'pending' and con_.get(f"/w/{w['id']}")[0] == 200 and rd.get(f"/w/{w['id']}")[0] == 404)
ed = con_.get(f"/w/{w['id']}?edit=1")[1]
check('the contributor edits an import, without notes and visibility', 'id="edit-form"' in ed and 'name="notes"' not in ed and 'name="hidden"' not in ed and 'h-hist' not in ed, [x for x in ('id="edit-form"', 'name="notes"', 'name="hidden"', 'h-hist') if x in ed])
put('UPDATE works SET notes=? WHERE id=?', 'kept ' + tag, w['id'])
c, _, _ = con_.post(f"/w/{w['id']}", title=w['title'], authors='Testauthor, Ana', year='2021', type='report', form='non-fiction', notes='changed', hidden='on')
x = one('SELECT * FROM works WHERE id=?', w['id'])
check('saved; notes and visibility as they were', c == 200 and x['year'] == 2021 and x['notes'] == 'kept ' + tag and x['vis_after'] == 'public', dict(x))
hide = one("SELECT id FROM works WHERE visibility='hidden' LIMIT 1")
if hide:
    was = one('SELECT warnings FROM imports WHERE id=?', first['id'])[0]
    put('UPDATE imports SET warnings=? WHERE id=?', json.dumps([f'!exact copy of a file in record {hide[0]}', '!exact copy of the unlinked file Personal/zz.pdf', f'!probably the same work as record {pub} (title)']), first['id'])
    for where in ('/settings/imports', f"/w/{w['id']}"):
        t, a = con_.get(where)[1], admin.get(where)[1]
        check(f'warnings about hidden records only for administrators: {where[:9]}', f'in record {hide[0]}' not in t and 'Personal/zz' not in t and f'as record {pub}' in t and f'in record {hide[0]}' in a)
    put('UPDATE imports SET warnings=? WHERE id=?', was, first['id'])
put("UPDATE works SET vis_after='hidden' WHERE id=?", w['id'])
con_.post('/settings/imports', action='approve', id=first['id'])
check('an import proposed as hidden is not for contributors', con_.get(f"/w/{w['id']}")[0] == 404 and f"/w/{w['id']}\"" not in con_.get('/settings/imports')[1] and one('SELECT state FROM imports WHERE id=?', first['id'])[0] == 'ready')
check('the edit form keeps an import hidden', re.search(r'name="hidden" checked', admin.get(f"/w/{w['id']}?edit=1")[1]) is not None)
put("UPDATE works SET vis_after='public' WHERE id=?", w['id'])
check('Imports says who sent it', f"sent by {names['contributor']}" in admin.get('/settings/imports')[1])
admin.post('/settings/imports', action='folder')
check('processing the folder does not queue them twice', one('SELECT count(*) FROM imports WHERE created_by=?', names['contributor'])[0] == 4)
con_.post('/settings/imports', action='approve', id=first['id'])        # by the contributor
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
