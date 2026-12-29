"""The dashboard for each kind of user. Run only against a copy: it adds users, files and reading positions, and removes them.
usage: dashboard.py URL ADMIN PASSWORD DB_PATH LIBRARY_ROOT"""
import http.cookiejar, os, re, secrets, sqlite3, sys, urllib.error, urllib.parse, urllib.request

base, user, pw, dbp, lib = sys.argv[1].rstrip('/'), *sys.argv[2:6]
fails = []


def check(name, ok, got=''):
    print('ok  ' if ok else 'FAIL', name, '' if ok else got)
    if not ok:
        fails.append(name)


def one(sql, *a):
    con = sqlite3.connect(dbp, timeout=20); con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, a).fetchone()
    finally:
        con.close()


def write(sql, *a):
    con = sqlite3.connect(dbp, timeout=20)
    con.execute(sql, a); con.commit(); con.close()


class Client:
    def __init__(self, name, password):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.first = self.req('/login', dict(username=name, password=password, next='/'))[1]
        self.csrf = re.search(r'name="csrf" value="([^"]+)"', self.get('/')[2]).group(1)

    def req(self, path, data=None):
        try:
            r = self.op.open(base + path, urllib.parse.urlencode(data).encode() if data else None)
        except urllib.error.HTTPError as e:
            r = e
        return r.status, r.url[len(base):], r.read().decode()

    def get(self, path):
        return self.req(path)

    def post(self, path, **data):
        return self.req(path, {'csrf': self.csrf, **data})


def stat(page, label):
    m = re.search(r'<a href="([^"]+)"[^>]*><span class="n num">([\d,]+)</span><span>' + re.escape(label) + '</span>', page)
    return (m.group(1), int(m.group(2).replace(',', ''))) if m else None


def section(page, name):
    m = re.search(rf'<section class="dash">\s*<div class="dash-h"><h2>{name}</h2>.*?</section>', page, re.S)
    return m.group(0) if m else ''


admin = Client(user, pw)
tag = secrets.token_hex(3)
rpw = secrets.token_urlsafe(12)
admin.post('/settings/users', action='add', username=f't{tag}', password=rpw, role='reader')
uid = one('SELECT id FROM users WHERE username=?', f't{tag}')[0]
rd = Client(f't{tag}', rpw)

# reader
page = rd.get('/')[2]
check('sign-in lands on the dashboard', rd.first == '/' and '<h1>Dashboard</h1>' in page, rd.first)
nav = re.search(r'<nav aria-label="Browse">.*?</nav>', page, re.S).group(0)
check('first menu entry, marked as current', re.search(r'<a [^>]*>', nav).group(0) == '<a href="/" aria-current="page">' and nav.count('aria-current') == 1)
check('nothing being read: no such section', 'Now reading' not in page)
check('six latest, link to the list', section(page, 'Recently added').count('class="row"') == 6 and 'href="/all?sort=added">See all' in page)
ids = lambda t: re.findall(r'class="row" href="/w/(\d+)"', t)
check('same order as Recently added', ids(section(page, 'Recently added')) == ids(rd.get('/all?sort=added')[2])[:6])
check('no administration figures', 'class="stats' not in page and '/settings' not in page)

con = sqlite3.connect(dbp)
books = con.execute("""SELECT w.id, wf.file_id FROM works w JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary'
    JOIN files f ON f.id=wf.file_id WHERE w.visibility='public' AND f.filetype='pdf' LIMIT 7""").fetchall()
hid = con.execute("""SELECT w.id, wf.file_id FROM works w JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary' WHERE w.visibility='hidden' LIMIT 1""").fetchone()
con.close()
put = lambda w, f, frac, at, done=0: write('INSERT OR REPLACE INTO progress(user_id,file_id,loc,frac,done,at) VALUES (?,?,?,?,?,?)', uid, f, '1', frac, done, at)
for i, (w, f) in enumerate(books[:6]):
    put(w, f, .1 * (i + 1), f'2026-01-0{i + 1}T00:00:00')
s = section(rd.get('/')[2], 'Now reading')
cards = lambda t: [int(x) for x in re.findall(r'class="card-text" href="/w/(\d+)"', t)]
check('six being read, latest first, no link', cards(s) == [w for w, _ in books[:6]][::-1] and 'See all' not in s, cards(s))
check('progress leads to the reader', all(f'href="/read/{f}"' in s for _, f in books[:6]) and 'class="pct num">60%<' in s and s.count('class="prog"') == 6)
put(*books[6], .9, '2026-02-01T00:00:00')
s = section(rd.get('/')[2], 'Now reading')
check('a seventh: still six, and a link to all', len(cards(s)) == 6 and cards(s)[0] == books[6][0] and 'href="/reading">See all 7' in s)
put(*books[6], .9, '2026-02-01T00:00:00', 1)
check('marked as read: gone', books[6][0] not in cards(section(rd.get('/')[2], 'Now reading')))
if hid:
    put(*hid, .5, '2026-03-01T00:00:00')
    check('hidden record never shown to a reader', f'/w/{hid[0]}"' not in rd.get('/')[2])

# administrator
page = admin.get('/')[2]
settings = admin.get('/settings')[2]
for label, dash in (('Records', 'Records'), ('Need review', 'For review'), ('Hidden records', 'Hidden'), ('Files',) * 2, ('Unlinked files', 'Unlinked'),
                    ('Missing files', 'Missing'), ('Author names to check', 'Dup. authors'), ('Users',) * 2, ('Errors, last 7 days', 'Errors')):
    check(f'{dash}: as in settings', stat(page, dash) == stat(settings, label) is not None, (stat(page, dash), stat(settings, label)))
links = set(re.findall(r'href="([^"]+)"', section(page, 'To do') + section(page, 'Overview')))
check(f'{len(links)} links open', all(admin.get(x)[0] == 200 for x in links))
b0, i0 = stat(page, 'In Bin'), stat(page, 'To import')
made = [os.path.join(lib, d, f'dash {tag}{x}') for d, x in (('_BIN/dash ' + tag, '.txt'), ('_IMPORT', '.txt'), ('_IMPORT', '.exe'))]
for p in made:
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w') as fh:
        fh.write(tag)
page = admin.get('/')[2]
check('BIN counted', stat(page, 'In Bin') == ('/settings/bin', b0[1] + 1), stat(page, 'In Bin'))
check('import folder counted, types not accepted left out', stat(page, 'To import') == ('/settings/catalog#folder', i0[1] + 1))
check('link target exists', 'id="folder"' in admin.get('/settings/catalog')[2])
for p in made:
    os.remove(p)
os.rmdir(os.path.dirname(made[0]))

# yearly login: no dashboard
y, ypw = one("SELECT username FROM users WHERE kind='yearly' AND disabled=0"), one("SELECT value FROM settings WHERE key='yearly_password'")
if y and ypw:
    sh = Client(y[0], ypw[0])
    page = sh.get('/')[2]
    check('yearly login starts at Everything', sh.first == '/all' and sh.get('/')[1] == '/all' and '<h1>Everything</h1>' in page, sh.first)
    check('yearly login: no Dashboard entry', '>Dashboard<' not in page and re.search(r'href="/all" aria-current="page"', page) is not None)
else:
    print('skip yearly login (not set up here)')

# the old address of the catalog
check('old links lead to the catalog', rd.get('/?q=design&sort=year')[1] == '/all?q=design&sort=year')

# authors: "Given Family" finds what "Family, Given" finds
con = sqlite3.connect(dbp)
name = con.execute("""SELECT j.value FROM works w JOIN json_each(w.authors) j WHERE w.visibility='public' AND j.value LIKE '%_, _%' AND j.value NOT LIKE '%"%'
    GROUP BY 1 ORDER BY count(*) DESC LIMIT 1""").fetchone()[0]
con.close()
family, given = [x.strip() for x in name.split(',')][:2]
found = lambda q: int(re.search(r'count num">([\d,]+)', rd.get('/all?' + urllib.parse.urlencode({'author': q}))[2] + 'count num">0').group(1).replace(',', ''))
n = found(f'"{name}"')
check('author search in either order', n > 0 and found(f'"{given} {family}"') >= n and found(f'{given} {family}') >= n, (n, found(f'"{given} {family}"')))
check('with another word, and without the name', found(f'{family} "{given} {family}"') >= n and found(f'{family} -"{given} {family}"') == found(family) - found(f'"{given} {family}"'))

admin.post('/settings/users', action='delete', id=uid)
print('\n', f'{len(fails)} FAILED: {fails}' if fails else 'all passed')
sys.exit(bool(fails))
