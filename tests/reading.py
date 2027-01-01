"""Reading positions, the Reading list, the main-file arrow and the notes filter, against a DEV instance on a throwaway copy.
python tests/reading.py URL ADMIN PASSWORD DB_PATH LIBRARY_ROOT"""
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


admin = Client(user, pw)
rp = secrets.token_hex(9)
admin.post('/settings/users', action='add', username=f'trd{tag}', password=rp, role='reader')
rd = Client(f'trd{tag}', rp)
uid = one('SELECT id FROM users WHERE username=?', f'trd{tag}')[0]
row = one("""SELECT w.id wid, a.file_id main, b.file_id alt FROM works w JOIN work_files a ON a.work_id=w.id AND a.role='primary'
    JOIN work_files b ON b.work_id=w.id AND b.role='alternative' JOIN files fa ON fa.id=a.file_id JOIN files fb ON fb.id=b.file_id
    WHERE w.visibility='public' AND fa.filetype='pdf' AND fb.filetype='epub' ORDER BY w.id LIMIT 1""")
wid, main, alt = row['wid'], row['main'], row['alt']
save = lambda c, f, loc, frac: c.raw(f'/progress/{f}', json.dumps({'loc': loc, 'frac': frac}).encode())[0]
prog = lambda u, f: one('SELECT * FROM progress WHERE user_id=? AND file_id=?', u, f)
aid = one('SELECT id FROM users WHERE username=?', user)[0]

check('opening alone saves nothing', rd.get(f'/read/{main}')[0] == 200 and prog(uid, main) is None)
check('position saved', save(rd, main, '12:0.5', .43) == 204 and prog(uid, main)['loc'] == '12:0.5')
check('bad positions refused', [save(rd, main, '1', x) for x in (2, -1, 'x', None)] == [400] * 4 and rd.raw(f'/progress/{main}', b'[1]')[0] == 400)
check('NaN refused', rd.raw(f'/progress/{main}', b'{"loc":"1","frac":NaN}')[0] == 400)
check('no CSRF, no save', rd._open(urllib.request.Request(f'{base}/progress/{main}', data=b'{"loc":"1","frac":0.1}', headers={'Content-Type': 'application/json'}))[0] == 403)
check('signed out: refused', Client('nobody', 'x').raw(f'/progress/{main}', b'{}')[0] in (401, 403))
check('reader opens there', 'data-loc="12:0.5"' in rd.get(f'/read/{main}')[1])
check("other users don't", 'data-loc' not in admin.get(f'/read/{main}')[1])
page = rd.get('/reading')[1]
check('in the Reading list with 43%', f'href="/w/{wid}"' in page and '43%' in page)
check("not in the admin's list", f'class="row" href="/w/{wid}"' not in admin.get('/reading')[1])
status = lambda c, w=wid: (re.search(r'<form class="status (\w+)"', c.get(f'/w/{w}')[1]) or [0, None])[1]
check('status on the record', status(rd) == 'reading' and 'style="width:43%"' in rd.get(f'/w/{wid}')[1] and status(admin) == 'unread')
title = one('SELECT title FROM works WHERE id=?', wid)[0]
lst = '/all?' + urllib.parse.urlencode({'title': title})
check('bar in listings', 'class="prog"' in rd.get(lst)[1])
row_in = lambda page, w=wid: f'class="row" href="/w/{w}"' in page
c, page, url = rd.post('/reading', action='read', id=wid)
check('mark as read leaves the list, with undo', url.endswith(f'?marked={main}') and 'Undo' in page and not row_in(page), url)
check('tick in listings and on the record', 'read-mark' in rd.get(lst)[1] and status(rd) == 'read')
save(rd, main, '13:0', .5)
check('stays read when opened again', prog(uid, main)['done'] == 1)
c, page, url = rd.post('/reading', action='undo', files=main)
check('undo', prog(uid, main)['done'] == 0 and url.endswith('/reading') and row_in(page), url)
c, page, url = rd.post(f'/progress/{main}/done', done='1', to=wid)
check('record: mark as read, stay there', url.endswith(f'/w/{wid}') and status(rd) == 'read')
rd.post(f'/progress/{main}/done', done='0', to=wid)
check('record: read to unread forgets the position', status(rd) == 'unread' and prog(uid, main) is None and 'data-loc' not in rd.get(f'/read/{main}')[1])
save(rd, main, '13:0', .5)
rd.post('/reading', action='unread', id=wid); rd.post(f'/progress/{main}/done', done='1', to=wid)
check('unread, then read: no old position', status(rd) == 'read' and 'data-loc' not in rd.get(f'/read/{main}')[1])
rd.post(f'/progress/{main}/done', done='0', to=wid); save(rd, main, '13:0', .5)

# reading starts after page 2
pages = lambda c, f, n, frac, loc=None: c.raw(f'/progress/{f}', json.dumps({'loc': loc or f'{n}:0', 'frac': frac, 'page': n}).encode())[0]
two = con.execute("""SELECT w.id w, wf.file_id f, w.title FROM works w JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary' JOIN files f ON f.id=wf.file_id
    WHERE w.visibility='public' AND f.filetype='pdf' AND w.id<>? ORDER BY w.id LIMIT 3""", (wid,)).fetchall()
a, b, d = two
check('page 2: not being read', pages(rd, a['f'], 2, .1) == 204 and prog(uid, a['f']) is None and status(rd, a['w']) == 'unread')
check('page 3: being read', pages(rd, a['f'], 3, .15) == 204 and status(rd, a['w']) == 'reading')
pages(rd, a['f'], 1, .01)
check('back on page 1: still being read', status(rd, a['w']) == 'reading' and prog(uid, a['f'])['loc'] == '1:0')
pages(rd, b['f'], 2, 1)
check('the end counts, whatever the page', status(rd, b['w']) == 'reading')
check('bad page refused', rd.raw(f"/progress/{a['f']}", b'{"loc":"1","frac":0.1,"page":"x"}')[0] == 400)
check('one or two pages: read when opened', rd.raw(f"/progress/{d['f']}", b'{"read":true}')[0] == 204 and status(rd, d['w']) == 'read')
rd.post(f"/progress/{d['f']}/done", done='0', to=d['w'])
check('read without a position: back to unread', status(rd, d['w']) == 'unread' and prog(uid, d['f']) is None)
rd.post(f"/progress/{d['f']}/done", done='1', to=d['w'])
check('unread: marked as read from the record', status(rd, d['w']) == 'read')

# the list: filter, order, bulk
order = lambda q='': [int(x) for x in re.findall(r'class="row" href="/w/(\d+)"', rd.get('/reading' + q)[1])]
check('filters', set(order()) == {wid, a['w'], b['w']} and order('?show=read') == [d['w']] and set(order('?show=all')) == {wid, a['w'], b['w'], d['w']}, (order(), order('?show=read')))
check('by progress', order('?sort=progress') == [b['w'], wid, a['w']], order('?sort=progress'))
for f, at in ((main, '2026-01-03'), (a['f'], '2026-01-02'), (b['f'], '2026-01-01')):
    x = sqlite3.connect(dbp, timeout=20); x.execute('UPDATE progress SET at=? WHERE user_id=? AND file_id=?', (at, uid, f)); x.commit(); x.close()
check('by last read', order() == [wid, a['w'], b['w']], order())
check('odd values fall back', order('?show=x&sort=y') == order())
bulk = lambda action, ids, **k: rd._open(urllib.request.Request(base + '/reading', data=urllib.parse.urlencode([('csrf', rd.csrf), ('action', action), *k.items(), *(('id', i) for i in ids)]).encode()))
before = [tuple(x) for x in con.execute('SELECT * FROM progress WHERE user_id=? ORDER BY file_id', (uid,))]
c, page, url = bulk('unread', [wid, a['w'], d['w']], show='all', sort='progress')
check('bulk unread keeps the view', 'show=all&sort=progress&marked=' in url and '3 records marked as unread' in page and order('?show=all') == [b['w']], url)
check('unread: opens at the start', 'data-loc' not in rd.get(f'/read/{main}')[1] and status(rd) == 'unread')
rd.post('/reading', action='undo', files=url.split('marked=')[1])
check('undo restores each as it was', [tuple(x) for x in con.execute('SELECT * FROM progress WHERE user_id=? ORDER BY file_id', (uid,))] == before)
c, page, url = bulk('read', [wid, a['w'], b['w']])
check('bulk read', '3 records marked as read' in page and order() == [] and 'You are not reading anything now' in page and len(order('?show=read')) == 4)
rd.post('/reading', action='undo', files=url.split('marked=')[1])
check('undo of bulk read', set(order()) == {wid, a['w'], b['w']} and order('?show=read') == [d['w']])
check('nothing selected', bulk('read', [])[2].endswith('/reading'))
check('unknown action refused', bulk('x', [wid])[0] == 400)
check("another user's list is untouched", admin.post('/reading', action='unread', id=wid)[0] == 200 and prog(uid, main)['done'] == 0)
bulk('unread', [a['w'], b['w'], d['w']])

# hidden records
hid = one("SELECT wf.file_id f, w.id w FROM works w JOIN work_files wf ON wf.work_id=w.id WHERE w.visibility='hidden' LIMIT 1")
if hid:
    check('no position in a hidden file', save(rd, hid['f'], '1', .5) == 404)

# main file
page = rd.get(f'/w/{wid}')[1]
check('readers have no arrow', f'/w/{wid}/main' not in page and 'aria-label="Download' in page and rd.post(f'/w/{wid}/main', file_id=alt)[0] == 403)
save(admin, main, '3:0', .1)
page = admin.get(f'/w/{wid}')[1]
check('warning names what is lost', 'your reading progress (10%) and the reading progress of 1 other user' in page)
save(rd, alt, 'epubcfi(/6/4)', .2)
c, page, _ = admin.post(f'/w/{wid}/main', file_id=alt)
check('main file changed, button follows', f'href="/read/{alt}" target="_blank" rel="noopener">Read EPUB' in page)
check('one main file', one("SELECT count(*) FROM work_files WHERE work_id=? AND role='primary'", wid)[0] == 1 and one('SELECT primary_filetype FROM works WHERE id=?', wid)[0] == 'epub')
check('old progress discarded, new kept', prog(uid, main) is None and prog(aid, main) is None and prog(uid, alt)['frac'] == .2)
check('no warning when nothing is lost', 'data-confirm="Make this the main file? This' in page)
other = one('SELECT file_id FROM work_files WHERE work_id<>? LIMIT 1', wid)[0]
check("another record's file refused", admin.post(f'/w/{wid}/main', file_id=other)[0] == 404)
admin.post(f'/w/{wid}/main', file_id=main)
check('changed back, no progress left', one('SELECT count(*) FROM progress WHERE file_id IN (?,?)', main, alt)[0] == 0 and 'data-confirm="Make' not in admin.get(f'/w/{wid}')[1])

# shared yearly login
y = one("SELECT id, username FROM users WHERE kind='yearly' AND disabled=0")
ypw = one("SELECT value FROM settings WHERE key='yearly_password'")
if y and ypw:
    sh = Client(y['username'], ypw[0]); sh.post('/welcome')
    home = sh.get('/')[1]
    check('yearly login: signed in, no Reading', 'nav-list' in home and 'href="/reading"' not in home and sh.get('/reading')[0] == 403 and sh.post('/reading', action='read', id=wid)[0] == 403 and status(sh) is None)
    check('yearly login: nothing stored', save(sh, main, '5:0', .3) == 403 and prog(y['id'], main) is None and sh.get(f'/read/{main}')[0] == 403)

# notes filter
n = lambda c: int(re.search(r'count num">([\d,]+)', c.get('/all?hasnotes=1')[1]).group(1).replace(',', ''))
check('has notes', n(admin) == one("SELECT count(*) FROM works WHERE visibility<>'pending' AND trim(coalesce(notes,''))<>''")[0])
check('readers cannot filter by notes', n(rd) == one("SELECT count(*) FROM works WHERE visibility='public'")[0])

# saved web pages: only our script may run
h = one("SELECT f.id FROM files f JOIN work_files wf ON wf.file_id=f.id JOIN works w ON w.id=wf.work_id WHERE f.filetype='html' AND w.visibility='public' LIMIT 1")
if h:
    r = rd.op.open(f'{base}/f/{h[0]}?view=1'); csp = r.headers['Content-Security-Policy']; t = r.read().decode('utf-8', 'replace')
    nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
    check('one allowed script', t.count(nonce) == 1 and 'allow-same-origin' not in csp and "unsafe-inline'; script" not in csp)

save(rd, main, '2:0', .2)
admin.post('/settings/users', action='delete', id=uid)
check("a deleted user's progress goes too", one('SELECT count(*) FROM progress WHERE user_id=?', uid)[0] == 0)
print('\n', f'{len(fails)} FAILED: {fails}' if fails else 'all passed')
sys.exit(bool(fails))
