"""The shared yearly login: message after signing in, ten downloads a day, no reading, no series page.
Usage: python tests/subscription.py BASE ADMIN PASSWORD DB LIBRARY  (on a copy: it changes the database)"""
import http.cookiejar, re, sqlite3, sys, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

base, user, pw, dbp = sys.argv[1:5]
fails = []


def check(name, cond, info=''):
    print('ok  ' if cond else 'FAIL', name, info if not cond else '')
    if not cond:
        fails.append(name)


def rows(sql, *a):
    con = sqlite3.connect(dbp, timeout=20); con.row_factory = sqlite3.Row
    try:
        r = con.execute(sql, a).fetchall(); con.commit(); return r
    finally:
        con.close()


class Client:
    def __init__(self, name, password, next='/'):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.first = self.req('/login', dict(username=name, password=password, next=next))
        self.csrf = re.search(r'name="csrf" value="([^"]+)"', self.first[2]).group(1)

    def req(self, path, data=None, **h):
        try:
            r = self.op.open(urllib.request.Request(base + path, urllib.parse.urlencode(data).encode() if data is not None else None, h), timeout=60)
        except urllib.error.HTTPError as e:
            r = e
        self.head = r.headers
        return r.status, r.url[len(base):], r.read().decode('utf-8', 'replace')

    def post(self, path, **d):
        return self.req(path, {'csrf': self.csrf, **d})


admin = Client(user, pw)
admin.post('/settings/users', action='yearly_on')
y = rows("SELECT id, username FROM users WHERE kind='yearly' AND disabled=0")[0]
ypw = rows("SELECT value FROM settings WHERE key='yearly_password'")[0][0]
rows('DELETE FROM downloads')
left = lambda: 10 - rows('SELECT count(*) FROM downloads WHERE user_id=?', y['id'])[0][0]
pick = lambda ft: rows("""SELECT wf.work_id w, f.id f, f.size FROM work_files wf JOIN files f ON f.id=wf.file_id JOIN works w ON w.id=wf.work_id
    WHERE wf.role='primary' AND w.visibility='public' AND f.missing=0 AND f.filetype=? AND f.size<60000000 ORDER BY f.size LIMIT 1""", ft)[0]
pdf, cbz, htm = pick('pdf'), pick('cbz'), pick('html')

# the message
s = Client(y['username'], ypw, f"/w/{pdf['w']}")
check('sign-in leads to the message', s.first[1].startswith('/welcome?next=') and 'Este acesso é partilhado.' in s.first[2] and '>Compreendi</button>' in s.first[2] and 'nav-list' not in s.first[2], s.first[:2])
check('nothing opens before it is confirmed', all(s.req(p)[1].startswith('/welcome') for p in ('/', '/all', '/account', '/search', '/series', f"/w/{pdf['w']}", f"/f/{pdf['f']}?dl=1")) and left() == 10)
check('...nor covers, posts', s.req(f"/cover/{pdf['f']}")[0] == 403 and s.post('/reading', action='read', id=1)[0] == 403)
check('needs the form token', s.req('/welcome', {'next': '/'})[0] == 403 and s.req('/all')[1].startswith('/welcome'))
check('confirmed: on to the page asked for', s.post('/welcome', next=f"/w/{pdf['w']}")[:2] == (200, f"/w/{pdf['w']}"))
check('not shown again in the session', s.req('/all')[1] == '/all' and s.req('/welcome')[1] == '/all')
s2 = Client(y['username'], ypw)
check('shown at the next sign-in', s2.first[1].startswith('/welcome'))
check('never leads off the site', all(Client(y['username'], ypw).post('/welcome', next=n)[1] == '/all' for n in ('//example.com', '/\\example.com', 'https://example.com')))
check('others never see it', '/welcome' not in admin.first[1] and admin.req('/welcome?next=/account')[1] == '/account')

# menu and reading
page = s.req('/all')[2]
check('no Series & collections', 'href="/series"' not in page and s.req('/series')[0] == 403)
for name, x in (('pdf', pdf), ('comic', cbz), ('web page', htm)):
    rec = s.req(f"/w/{x['w']}")[2]
    check(f'{name}: no Read button or link, download stays', '/read/' not in rec and 'rec-actions' not in rec and f"/f/{x['f']}?dl=1" in rec)
    check(f'{name}: reader refused', s.req(f"/read/{x['f']}")[0] == 403)
check('comic pages refused', s.req(f"/comic/{cbz['f']}/pages")[0] == 403 and s.req(f"/comic/{cbz['f']}/p/0")[0] == 403)
check('none of this counted', left() == 10)
check('others keep the Read button', f"/read/{pdf['f']}" in admin.req(f"/w/{pdf['w']}")[2] and admin.req(f"/read/{pdf['f']}")[0] == 200)

# downloads
acc = lambda c=s: re.search(r'<p class="balloon" lang="pt">(.*?)</p>', c.req('/account')[2]).group(1)
check('account: ten left', acc().startswith('Restam 10 de 10 downloads'), acc())
st = s.req(f"/f/{pdf['f']}?dl=1")[0]
check('a download counts', st == 200 and left() == 9 and s.head['Content-Disposition'].startswith('attachment') and 'no-store' in s.head['Cache-Control'])
s.req(f"/f/{htm['f']}?view=1")
check('viewing is a download too', s.head['Content-Disposition'].startswith('attachment') and left() == 8)
st = s.req(f"/f/{pdf['f']}", Range='bytes=0-9')[0]
check('no parts: the whole file, counted', st == 200 and int(s.head['Content-Length']) == pdf['size'] and left() == 7)
check('a file that does not exist does not count', s.req('/f/99999999?dl=1')[0] == 404 and left() == 7)
s2.post('/welcome')
check('shared by every session', acc(s2).startswith('Restam 7 de 10'))
with ThreadPoolExecutor(12) as ex:
    def one(_):
        c = Client.__new__(Client); c.op = s.op
        return c.req(f"/f/{pdf['f']}?dl=1")[0]
    got = sorted(ex.map(one, range(12)))
check('twelve at once: only the seven left', got == [200] * 7 + [429] * 5 and left() == 0, got)
st, _, page = s2.req(f"/f/{pdf['f']}?dl=1")
check('limit reached: a page says so', st == 429 and 'O limite de dez downloads por dia foi atingido' in page)
check('account: none left', acc().startswith('Não restam downloads'))
check('others are not limited', admin.req(f"/f/{pdf['f']}?dl=1")[0] == 200)
rows("DELETE FROM downloads WHERE id=(SELECT max(id) FROM downloads)")
check('account: one left', acc().startswith('Resta 1 de 10 downloads'), acc())
rows("UPDATE downloads SET day='2020-01-01'")
check('a new day: ten again', acc().startswith('Restam 10 de 10'))
check('...and the old count is cleared', s.req(f"/f/{pdf['f']}?dl=1")[0] == 200 and left() == 9)
print('\n', f'{len(fails)} FAILED' if fails else 'all passed')
sys.exit(1 if fails else 0)
