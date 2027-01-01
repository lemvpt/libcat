"""Smoke test against a running instance: python tests/smoke.py http://127.0.0.1:8181 USER PASSWORD
Read-only except for a CSRF-protected no-op POST. Exits non-zero on any failure."""
import re, sys, urllib.parse, urllib.request, http.cookiejar

base, user, pw = sys.argv[1].rstrip('/'), sys.argv[2], sys.argv[3]
jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
fails = []


def get(path, expect=200):
    try:
        r = op.open(base + path)
        code, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read()
    ok = code == expect if isinstance(expect, int) else code in expect
    print(('ok  ' if ok else 'FAIL'), code, path, len(body))
    if not ok:
        fails.append((path, code, body[:300]))
    return body.decode('utf-8', 'replace')


def has(path, text):
    if text not in get(path):
        print('FAIL', path, 'lacks', text)
        fails.append((path, 'lacks', text))


def post(path, data):
    req = urllib.request.Request(base + path, data=urllib.parse.urlencode(data).encode(), method='POST')
    try:
        r = op.open(req); return r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')


# anonymous: redirected to login, files refused
anon = urllib.request.build_opener()
try:
    anon.open(base + '/f/1'); fails.append(('/f/1 anonymous', 200, b''))
except urllib.error.HTTPError as e:
    print('ok  ', e.code, '/f/1 anonymous refused')

code, body = post('/login', {'username': user, 'password': pw, 'next': '/'})
print('login', code)
home = get('/')
csrf = re.search(r'name="csrf" value="([^"]+)"', home).group(1)
code, _ = post('/settings/catalog/options', {'site_title': 'LIBCAT', 'cite_sentence_case': '1'})
print('csrf post', code)
code, _ = post('/settings/catalog/options', {'csrf': csrf, 'site_title': 'LIBCAT', 'cite_sentence_case': '1'})
print('csrf post ok', code)
post('/account/colour', {'csrf': csrf, 'highlight': '#ffe600'})
has('/account', '--accent-l:#7a6e00')
post('/account/colour', {'csrf': csrf, 'highlight': 'red;}</style>'})
has('/account', '--accent-l:#7a6e00')          # refused, colour unchanged
post('/account/colour', {'csrf': csrf, 'highlight': '#ffe600', 'reset': '1'})
has('/account', '--brand:#ff3c00')
has('/account', '--bg-l:#faf8f4')           # the default backgrounds are back
has('/account', '--bg-d:#151417')
has('/settings/review?q=zzzqqq', 'role="search"')      # a filter that matches nothing keeps its form, to clear it

for path in ['/all?view=gallery', '/all?view=list', '/all?q=avatar', '/all?q=merleau-ponty', '/all?q=%22virtual+worlds%22+-second',
             '/all?form=fiction', '/all?ft=epub', '/all?ft=cbr&ft=cbz', '/all?theme=virtual-worlds&theme=avatars-identity', '/all?tag=1',
             '/all?author=turkle&sort=year', '/all?year_from=1990&year_to=2000&sort=added&dir=asc', '/all?added_from=2015-01-01&added_to=2016-12-31',
             '/all?folder=11%20Comics/Transmetropolitan', '/all?series=1', '/all?q=%22unbalanced', '/all?q=*', '/all?q=a:b(c)',
             '/', '/?q=avatar', '/search', '/reading', '/all?hasnotes=1', '/authors', '/authors?sort=count', '/authors?sort=added', '/authors?sort=published', '/authors?sort=read', '/authors?sort=shared', '/authors?sort=x', '/authors?form=fiction&sort=added', '/authors?form=x', '/themes?form=fiction', '/themes?form=non-fiction&sort=count', '/tags?form=fiction', '/tags?form=non-fiction&sort=count',
             '/themes', '/themes?sort=count', '/tags', '/tags?sort=count', '/series', '/folders', '/folders?path=02%20Art', '/folders?path=90%20Personal',
             '/account', '/settings', '/settings/catalog', '/settings/review', '/settings/review?q=a&page=2', '/settings/authors', '/settings/authors?q=bail', '/settings/unlinked', '/settings/missing', '/settings/filetypes', '/settings/export', '/settings/maintenance', '/settings/bin', '/settings/options', '/settings/shares', '/settings/imports', '/w/1999?edit=1', '/all?vis=pending', '/settings/users/new', '/settings/users/signins', '/settings/log', '/settings/log?level=ALL', '/favicon.ico', '/settings/themes', '/settings/themes?edit=scifi', '/settings/tags', '/settings/tags?sort=most', '/settings/tags?sort=fewest', '/settings/themes?new=1', '/settings/users',
             '/settings/diagnostics', '/settings/diagnostics?level=ALL', '/settings/activity', '/settings/catalog/bulk?ft=djvu',
             '/settings/bin/redundant%20copies', '/export/works.csv', '/export/files.csv', '/export/results.csv?ft=epub',
             '/settings/jobs.json']:
    get(path)
for path in ['/w/999999', '/f/999999', '/read/999999']:
    get(path, 404)

# a record of each kind, its reader and file
import sqlite3, os
db = sqlite3.connect(os.environ.get('DB', 'data-dev/library.sqlite'))
for ft in ('pdf', 'epub', 'cbr', 'cbz', 'jpg', 'azw3', 'mobi', 'doc'):
    r = db.execute('''SELECT wf.work_id, f.id FROM files f JOIN work_files wf ON wf.file_id=f.id
                      WHERE f.filetype=? AND wf.role='primary' LIMIT 1''', (ft,)).fetchone()
    if not r:
        continue
    get(f'/w/{r[0]}'); get(f'/w/{r[0]}?edit=1'); get(f'/read/{r[1]}', (200, 303)); get(f'/cover/{r[1]}', (200, 204))
    if ft in ('cbr', 'cbz'):
        get(f'/comic/{r[1]}/pages'); get(f'/comic/{r[1]}/p/0')
print('\n', 'FAILURES:' if fails else 'all passed', len(fails))
for f in fails:
    print(f)
sys.exit(1 if fails else 0)
