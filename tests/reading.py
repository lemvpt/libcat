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
check('bar on the record', 'rec-prog' in rd.get(f'/w/{wid}')[1] and 'rec-prog' not in admin.get(f'/w/{wid}')[1])
title = one('SELECT title FROM works WHERE id=?', wid)[0]
lst = '/all?' + urllib.parse.urlencode({'title': title})
check('bar in listings', 'class="prog"' in rd.get(lst)[1])
c, page, url = rd.post(f'/progress/{main}/done', done='1')
check('mark as read leaves the list, with undo', url.endswith(f'marked={main}') and 'Undo' in page and f'class="row" href="/w/{wid}"' not in page)
check('tick in listings and on the record', 'read-mark' in rd.get(lst)[1] and 'read-mark' in rd.get(f'/w/{wid}')[1])
save(rd, main, '13:0', .5)
check('stays read when opened again', prog(uid, main)['done'] == 1)
rd.post(f'/progress/{main}/done', done='0')
check('undo', prog(uid, main)['done'] == 0 and f'class="row" href="/w/{wid}"' in rd.get('/reading')[1])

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
    sh = Client(y['username'], ypw[0])
    home = sh.get('/')[1]
    check('yearly login: signed in, no Reading', 'nav-list' in home and 'href="/reading"' not in home and sh.get('/reading')[0] == 403)
    check('yearly login: nothing stored', save(sh, main, '5:0', .3) == 403 and prog(y['id'], main) is None and 'data-track' not in sh.get(f'/read/{main}')[1])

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
