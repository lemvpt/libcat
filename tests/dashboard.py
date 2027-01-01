"""The dashboard for each kind of user. Run only against a copy: it adds users, files and reading positions, and removes them.
usage: dashboard.py URL ADMIN PASSWORD DB_PATH LIBRARY_ROOT"""
import html, http.cookiejar, os, re, secrets, sqlite3, sys, urllib.error, urllib.parse, urllib.request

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
check('six latest, link to the list', section(page, 'Latest entries').count('class="row"') == 6 and 'href="/all?sort=added">See all' in page)
ids = lambda t: re.findall(r'class="row" href="/w/(\d+)"', t)
check('same order as Recently added', ids(section(page, 'Latest entries')) == ids(rd.get('/all?sort=added')[2])[:6])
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
for label, dash in (('Need review', 'For review'), ('Hidden records', 'Hidden'), ('Unlinked files', 'Unlinked'),
                    ('Missing files', 'Missing'), ('Author names to check', 'Dup. authors'), ('Errors, last 7 days', 'Errors')):
    check(f'{dash}: as in settings', stat(page, dash) == stat(settings, label) is not None, (stat(page, dash), stat(settings, label)))
links = set(re.findall(r'href="([^"]+)"', section(page, 'Overview')))
check('one boxed group', 'class="stats boxed"' in section(page, 'Overview') and '<h2>To do</h2>' not in page and not any(stat(page, x) for x in ('Records', 'Files', 'Users')))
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
    check('yearly login: no Folders', 'href="/folders"' not in page and sh.get('/folders')[0] == 403 and sh.get('/folders?path=x')[0] == 403)
    p = one("""SELECT wf.work_id, f.id, f.path, f.name FROM work_files wf JOIN files f ON f.id=wf.file_id JOIN works w ON w.id=wf.work_id
        WHERE wf.role<>'primary' AND w.visibility='public' AND f.missing=0 AND f.filetype IN ('epub','pdf') LIMIT 1""")
    seen = lambda c, u, t: html.escape(t) in c.get(u)[2] or t in html.unescape(c.get(u)[2])
    rec, rdr = f'/w/{p[0]}', f'/read/{p[1]}'
    check('yearly login: no file names or paths', not any(seen(sh, u, t) for u in (rec, rdr) for t in (p[2], p[3])))
    check('yearly login: opens and downloads', f'href="/f/{p[1]}?dl=1"' in sh.get(rec)[2] and f'href="{rdr}"' in sh.get(rec)[2] and sh.get(rdr)[0] == 200)
    check('reader keeps file paths', seen(rd, rec, p[2]))
    check('reader keeps Folders', 'href="/folders"' in rd.get('/all')[2] and rd.get('/folders')[0] == 200)
    check('yearly login: no Dashboard entry', '>Dashboard<' not in page and re.search(r'href="/all" aria-current="page"', page) is not None)
else:
    print('skip yearly login (not set up here)')

# search fields of the lists: any field of the records, not only what is shown
import html, json, time, unicodedata
fold = lambda t: ''.join(c for c in unicodedata.normalize('NFD', t.lower()) if not unicodedata.combining(c))
find = lambda c, kind, q, form='': json.loads(c.get(f'/find/{kind}?' + urllib.parse.urlencode({'q': q, 'form': form}))[2])
con = sqlite3.connect(dbp); con.row_factory = sqlite3.Row
w = con.execute("""SELECT w.*, wf.file_id FROM works w JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary' WHERE w.visibility='public' AND w.authors LIKE '%, %'
    AND w.doi<>'' AND w.summary<>'' AND w.themes LIKE '["%' LIMIT 1""").fetchone()
theme = con.execute('SELECT t.label FROM themes t JOIN work_themes x ON x.theme_id=t.id WHERE x.work_id=?', (w['id'],)).fetchone()[0]
con.close()
first = json.loads(w['authors'])[0]
put(w['id'], w['file_id'], .4, '2026-04-01T00:00:00')
row = re.search(rf'<li data-item data-search="([^"]*)">(?:(?!</li>).)*?href="/w/{w["id"]}"', rd.get('/reading')[2], re.S)
text = html.unescape(row.group(1)) if row else ''
check('reading list: full names, DOI, summary, themes', all(fold(x) in text for x in (first, w['doi'], w['summary'][:60], theme)), text[:200])
t0 = time.time()
got = find(rd, 'authors', w['title'])
check('authors by title', first.strip() in got, got[:5])
check('answers within a second', time.time() - t0 < 1, time.time() - t0)
check('themes by author', theme in find(rd, 'themes', ' '.join(reversed(first.split(',')))))
check('nothing for nothing', find(rd, 'tags', '') == [] and find(rd, 'authors', 'zz' + tag) == [] and rd.get('/find/users?q=a')[0] == 404)
note = 'note' + tag
write("UPDATE works SET notes=coalesce(notes,'')||? WHERE id=?", note, w['id'])
check('notes: administrators only', first.strip() in find(admin, 'authors', note) and find(rd, 'authors', note) == [] and note not in rd.get('/reading')[2])
write("UPDATE works SET notes=replace(notes,?,'') WHERE id=?", note, w['id'])
hidden = one("SELECT title, authors FROM works WHERE visibility='hidden' AND authors LIKE '[\"%' AND length(title)>12 LIMIT 1")
if hidden:
    check('hidden records: administrators only', find(rd, 'authors', hidden[0]) == [] and find(admin, 'authors', hidden[0]) != [])
sr = lambda q='': re.findall(r'<tr data-item data-search="([^"]*)"><td><a href="/all\?series=(\d+)">.*?<td class="num">(\d+)</td><td class="faint">(\d*)(?:–(\d+))?</td>(?:<td class="faint nw">([\d-]*)</td>)?', rd.get('/series' + q)[2])
base_order, desc = sr(), lambda v: v == sorted(v, reverse=True)
check('series: note gone, all sorts', len(base_order) > 0 and 'Comic runs' not in rd.get('/series')[2] and all(sorted(x[1] for x in sr('?sort=' + k)) == sorted(x[1] for x in base_order) for k in ('count', 'added', 'published')))
check('series: by records, added, published', desc([int(x[2]) for x in sr('?sort=count')]) and desc([x[5] for x in sr('?sort=added')]) and desc([x[4] or x[3] for x in sr('?sort=published')]))
vol = one("SELECT series_id, title FROM works WHERE series_id IS NOT NULL AND visibility='public' LIMIT 1")
check('series: found by a volume', all(p in next(html.unescape(x[0]) for x in base_order if x[1] == str(vol[0])) for p in fold(vol[1]).split()))

# the review queue is filtered by any field too
was = one('SELECT needs_review FROM works WHERE id=?', w['id'])[0]
write('UPDATE works SET needs_review=1 WHERE id=?', w['id'])
rv = lambda q: f'name="title_{w["id"]}"' in admin.get('/settings/review?' + urllib.parse.urlencode({'q': q}))[2]
check('review queue: any field', rv(' '.join(reversed(first.split(',')))) and rv(w['doi']) and rv(theme) and not rv('zz' + tag))
write('UPDATE works SET needs_review=? WHERE id=?', was, w['id'])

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

# activity: figures on the settings overview, history by user, share links by user
write("INSERT INTO audit(at,user,action,target,detail) VALUES (strftime('%Y-%m-%dT%H:%M:%SZ','now'),?,'edit','work:1','x')", f'u&{tag}')
write("INSERT INTO audit(at,user,action,target,detail) VALUES ('2020-02-03T10:00:00Z',?,'tag-add','tag:1','x')", f'u&{tag}')
u = urllib.parse.quote(f'u&{tag}')
num = lambda t: int(re.search(r'<figcaption><b>([\d,]+) change', t).group(1).replace(',', ''))
act = lambda **k: admin.get('/settings?' + urllib.parse.urlencode(k))[2]
n = lambda q, *a: one('SELECT count(*) FROM audit WHERE ' + q, *a)[0]
check('activity: all of it', num(act(period='all')) == n('1'), (num(act(period='all')), n('1')))
check('activity: last 7 days', num(act(period='7')) == n("at >= date('now','-6 days')"))
for per, bars in (('24h', 24), ('7', 7), ('30', 30), ('365', 12)):
    t = act(period=per); tips = [int(x.replace(',', '')) for x in re.findall(r'class="tip"><b>([\d,]+)<', t)]
    check(f'activity: period {per}, {bars} bars that add up', len(tips) == bars and sum(tips) == num(t), (len(tips), sum(tips), num(t)))
check('activity: last 24 hours, by hour', num(act(period='24h')) == n("at >= strftime('%Y-%m-%dT%H','now','-23 hours')") and 'per hour' in act(period='24h')
      and num(act(period='24h', user=f'u&{tag}')) == 1)
check('activity: one user, period', num(act(period='30', user=f'u&{tag}')) == 1 and num(act(period='all', user=f'u&{tag}')) == 2)
check('activity: link to the history of the user', f'href="/settings/activity?user={u}"' in act(period='all'))
check('activity: nonsense is harmless', admin.get('/settings?period=x&user=%3Cb%3E')[0] == 200 and '<b><b>' not in act(user='<b>') and 'No changes in this period' in act(user='<b>'))
page = admin.get('/settings/activity?user=' + u)[2]
body = page[page.index('<tbody>'):]
check('history of one user', body.count('<tr>') == 2 and '2 changes' in page)
check('history: pages', admin.get('/settings/activity?page=2')[0] == 200)
pub = one("SELECT w.id, wf.file_id FROM works w JOIN work_files wf ON wf.work_id=w.id WHERE w.visibility='public' LIMIT 1")
for by in (f'a{tag}', f'b{tag}'):
    write("INSERT INTO shares(token_hash,file_id,work_id,created_by,created_at,expires_at) VALUES (?,?,?,?,'2026-01-01','2099-01-01')", secrets.token_hex(8), pub[1], pub[0], by)
page = admin.get(f'/settings/shares?user=a{tag}')[2]
check('share links of one user', f'· a{tag}</td>' in page and f'· b{tag}</td>' not in page and f'<option selected>a{tag}</option>' in page)
before = one('SELECT count(*) FROM shares WHERE revoked=1')[0]
admin.post('/settings/shares', action='revoke_all', user=f'a{tag}')
check('revoke all: only those of the user shown', one('SELECT count(*) FROM shares WHERE revoked=1')[0] == before + 1 and one('SELECT revoked FROM shares WHERE created_by=?', f'b{tag}')[0] == 0)
write('DELETE FROM shares WHERE created_by IN (?,?)', f'a{tag}', f'b{tag}')
write('DELETE FROM audit WHERE user=?', f'u&{tag}')
admin.post('/settings/users', action='delete', id=uid)
print('\n', f'{len(fails)} FAILED: {fails}' if fails else 'all passed')
sys.exit(bool(fails))
