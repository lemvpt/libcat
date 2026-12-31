"""Uploaded covers, against a DEV instance (changes the cover of one record, then removes it):
python tests/cover.py URL ADMIN PASSWORD DB_PATH"""
import http.cookiejar, io, json, os, re, sqlite3, sys, urllib.error, urllib.parse, urllib.request
from PIL import Image

base, user, pw, dbp = sys.argv[1].rstrip('/'), *sys.argv[2:5]
con = sqlite3.connect(dbp); fails = []
own = os.path.join(os.path.dirname(dbp), 'own-covers')
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def req(path, data=None, o=op, **h):
    try:
        r = o.open(urllib.request.Request(base + path, data, h)); return r.status, r.read(), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, e.read(), ''


def check(name, ok, info=''):
    print('ok  ' if ok else 'FAIL', name, '' if ok else info)
    if not ok: fails.append(name)


def pic(fmt, size=(800, 1200), mode='RGB', color=(200, 30, 30), **k):
    b = io.BytesIO(); Image.new(mode, size, color).save(b, fmt, **k); return b.getvalue()


req('/login', urllib.parse.urlencode({'username': user, 'password': pw, 'next': '/'}).encode())
wid = con.execute("SELECT id FROM works WHERE visibility='public' AND cover IS NULL ORDER BY id LIMIT 1").fetchone()[0]
title = con.execute('SELECT title FROM works WHERE id=?', (wid,)).fetchone()[0]
csrf = re.search(rb'name="csrf" value="([^"]+)', req(f'/w/{wid}?edit=1')[1])[1].decode()
send = lambda b: req(f'/w/{wid}/cover', b, **{'X-CSRF': csrf, 'Content-Type': 'application/octet-stream'})
name = lambda: con.execute('SELECT cover FROM works WHERE id=?', (wid,)).fetchone()[0]
stored = lambda: set(os.listdir(own)); before = stored()

s, b, _ = send(pic('JPEG')); src = json.loads(b)['src']
check('jpeg accepted', s == 200 and name() in src, b)
s, b, _ = req(src); im = Image.open(io.BytesIO(b))
check('served as a reduced webp', s == 200 and im.format == 'WEBP' and im.size == (600, 900), im)
check('shown on the record and in lists', src.encode() in req(f'/w/{wid}')[1] and src.encode() in req('/all?per=500&title=' + urllib.parse.quote(title))[1])
check('the record page knows its size', src.encode() + b'" alt="" width="600" height="900"' in req(f'/w/{wid}')[1])
first = name()
ex = Image.Exif(); ex[0x112] = 6
s, b, _ = send(pic('JPEG', (1200, 800), exif=ex)); im = Image.open(io.BytesIO(req(json.loads(b)['src'])[1]))
check('sideways phone photo turned upright', im.height > im.width, im.size)
check('the replaced image is removed', f'{first}.webp' not in stored() and len(stored() - before) == 1)
for f, m, c in (('PNG', 'RGBA', (0, 0, 0, 0)), ('WEBP', 'RGB', (1, 2, 3)), ('GIF', 'P', 1)):
    s, b, _ = send(pic(f, mode=m, color=c)); check(f'{f} accepted', s == 200, b)
    if f == 'PNG': check('transparent becomes white', Image.open(io.BytesIO(req(json.loads(b)['src'])[1])).convert('RGB').getpixel((9, 9))[0] > 250)
now = name()
for label, body in (('text', b'hello'), ('svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>'), ('cut off', pic('PNG')[:60]), ('tiny', pic('PNG', (9, 9))),
                    ('huge', pic('PNG', (9000, 9000))), ('tiff', pic('TIFF'))):
    s, b, _ = send(body); check(f'{label} refused, cover kept', s == 400 and b'error' in b and name() == now, (s, b))
check('over 20 MB refused', send(b'x' * (20 * 1024 * 1024 + 1))[0] == 413 and name() == now)
check('needs the form token', req(f'/w/{wid}/cover', b'x', **{'X-CSRF': 'no'})[0] == 403)
anon = urllib.request.build_opener()
check('not shown without signing in', req(f'/cover/r/{wid}', o=anon)[0] != 200 or '/login' in req(f'/cover/r/{wid}', o=anon)[2])
s, b, _ = send(b''); check('removed: back to the file cover', s == 200 and json.loads(b)['src'] is None and name() is None and stored() == before)
print('\nFAILURES: ' + ', '.join(fails) if fails else '\n all passed'); sys.exit(bool(fails))
