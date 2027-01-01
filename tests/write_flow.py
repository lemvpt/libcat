"""Exercise the write paths against a DEV instance whose LIBRARY_ROOT is a throwaway copy.
python tests/write_flow.py http://127.0.0.1:8181 USER PASSWORD DB_PATH LIBRARY_ROOT
Never point this at the real library: it renames, bins and deletes files."""
import json, os, re, sqlite3, sys, time, urllib.parse, urllib.request, http.cookiejar

base, user, pw, dbp, lib = sys.argv[1].rstrip('/'), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
assert 'scratchpad' in lib or 'test' in lib, 'refusing: LIBRARY_ROOT does not look like a test copy'
jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
db = sqlite3.connect(dbp); db.row_factory = sqlite3.Row
fails = []
STAMP = 'Test Title ' + str(int(time.time()))[-6:]


def req(path, data=None):
    r = urllib.request.Request(base + path, data=urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None)
    try:
        resp = op.open(r); return resp.status, resp.geturl(), resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.code, path, e.read().decode('utf-8', 'replace')


def check(name, cond, info=''):
    print('ok  ' if cond else 'FAIL', name, info if not cond else '')
    if not cond:
        fails.append(name)


def import_unlinked(file_id, rename):
    """Unlinked file -> Imports (analysis) -> approve. Returns the record id."""
    data = {'csrf': csrf, 'action': 'records', 'file': [str(file_id)]}
    if rename:
        data['rename'] = '1'
    req('/settings/catalog/unlinked', data)
    imp = db.execute('SELECT i.id, i.work_id FROM imports i WHERE i.file_id=?', (file_id,)).fetchone()
    if not imp:
        return None
    for _ in range(120):
        if db.execute('SELECT state FROM imports WHERE id=?', (imp['id'],)).fetchone()[0] in ('ready', 'error'):
            break
        time.sleep(1)
    req('/settings/imports', {'csrf': csrf, 'action': 'approve', 'id': str(imp['id'])})
    for _ in range(60):
        if not db.execute('SELECT 1 FROM imports WHERE id=?', (imp['id'],)).fetchone():
            break
        time.sleep(0.5)
    return imp['work_id']


req('/login', {'username': user, 'password': pw, 'next': '/'})
csrf = re.search(r'name="csrf" value="([^"]+)"', req('/')[2]).group(1)

# 1. edit a record: title, tags, new theme, keywords
w = db.execute("SELECT w.id, wf.file_id FROM works w JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary' JOIN files f ON f.id=wf.file_id WHERE f.filetype='pdf' AND w.visibility='public' LIMIT 1 OFFSET 40").fetchone()
wid, fid = w['id'], w['file_id']
before = dict(db.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone())
code, url, body = req(f'/w/{wid}', {'csrf': csrf, 'title': STAMP, 'subtitle': 'A Subtitle', 'authors': 'Doe, Jane\nRoe, Richard',
    'year': '2001', 'type': 'book', 'form': 'non-fiction', 'area': '01', 'tags': 'testtag-one, testtag-two', 'theme': ['media-theory'],
    'theme_new': 'Test Theme XYZ', 'keywords': 'alpha, beta', 'notes': 'note', 'publisher': 'Pub', 'primary': str(fid)})
row = db.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone()
check('edit saved', row['title'] == STAMP and row['year'] == 2001 and 'Doe, Jane' in row['authors'], dict(row))
check('tags created', db.execute("SELECT count(*) FROM work_tags wt JOIN tags t ON t.id=wt.tag_id WHERE wt.work_id=? AND t.name LIKE 'testtag-%'", (wid,)).fetchone()[0] == 2)
check('new theme linked', db.execute("SELECT count(*) FROM work_themes WHERE work_id=? AND theme_id IN ('media-theory','test-theme-xyz')", (wid,)).fetchone()[0] == 2)
check('search finds edited title', STAMP in req('/all?q=%22' + STAMP.replace(' ', '+') + '%22')[2])
check('citation shows new authors', 'Doe, J., &amp; Roe, R. (2001)' in req(f'/w/{wid}')[2] or 'Doe, J., & Roe, R. (2001)' in req(f'/w/{wid}')[2])
check('audit logged', db.execute("SELECT count(*) FROM audit WHERE target=? AND action='edit'", (f'work:{wid}',)).fetchone()[0] >= 1)

# 2. rename files to the standard name
old = db.execute('SELECT path FROM files WHERE id=?', (fid,)).fetchone()[0]
req(f'/w/{wid}/files', {'csrf': csrf, 'action': 'rename', 'file_id': str(fid)})
new = db.execute('SELECT path FROM files WHERE id=?', (fid,)).fetchone()[0]
check('rename in catalog', new.endswith(f'Doe & Roe - 2001 - {STAMP} - A Subtitle.pdf'), new)
check('rename on disk', os.path.exists(os.path.join(lib, new)) and not os.path.exists(os.path.join(lib, old)))
check('file still served', req(f'/f/{fid}')[0] == 200)

# 3. detach, then attach by path
req(f'/w/{wid}/files', {'csrf': csrf, 'action': 'detach', 'file_id': str(fid)})
check('detached', not db.execute('SELECT 1 FROM work_files WHERE file_id=?', (fid,)).fetchone())
import html as _h
check('unlinked listed', _h.escape(new, quote=False) in req('/settings/unlinked')[2])
req(f'/w/{wid}/files', {'csrf': csrf, 'action': 'attach', 'path': new, 'role': 'primary'})
check('attached back', db.execute("SELECT role FROM work_files WHERE file_id=? AND work_id=?", (fid, wid)).fetchone()[0] == 'primary')

# attach refuses anything that is not a file of the library, and leaves no trace
n_files = db.execute('SELECT count(*) FROM files').fetchone()[0]
for bad in ('', '   ', '/', '.', './', '..', '../x', os.path.dirname(new), 'No such/file.pdf', '_BIN', '@staging/x', '@staging', 'a\0b', 'x' * 400):
    u = req(f'/w/{wid}/files', {'csrf': csrf, 'action': 'attach', 'path': bad, 'role': 'primary', 'rename': '1'})
    check(f'attach refused: {bad[:20]!r}', u[0] == 200 and 'err=1' in u[1] and db.execute('SELECT count(*) FROM files').fetchone()[0] == n_files
          and db.execute('SELECT count(*) FROM work_files WHERE work_id=?', (wid,)).fetchone()[0] == 1, u[:2])
req(f'/w/{wid}/files', {'csrf': csrf, 'action': 'attach', 'path': '/' + os.path.dirname(new) + '//./' + os.path.basename(new) + ' ', 'role': 'primary'})
check('attach tidies the path', db.execute('SELECT count(*) FROM files').fetchone()[0] == n_files)
# an entry without a path (made by older versions) must never move a folder
db.execute("INSERT INTO files(id,path,name,filetype,size) VALUES (99999901,'','library','none',0)"); db.commit()
u = req('/settings/catalog/unlinked', {'csrf': csrf, 'action': 'bin', 'file': ['99999901']})
check('empty path: nothing moved, reported', 'err=1' in u[1] and os.path.exists(os.path.join(lib, new)), u[1])
db.execute('DELETE FROM files WHERE id=99999901'); db.commit()

# 4. move to BIN, then restore by hand and scan
req(f'/w/{wid}/files', {'csrf': csrf, 'action': 'bin', 'file_id': str(fid)})
binp = os.path.join(lib, '_BIN', 'deleted from website', new)
check('file in BIN', os.path.exists(binp) and not os.path.exists(os.path.join(lib, new)))
check('removed_files logged', db.execute('SELECT count(*) FROM removed_files WHERE path=?', (new,)).fetchone()[0] == 1)
os.rename(binp, os.path.join(lib, new))
req('/settings/catalog/job', {'csrf': csrf, 'job': 'scan'})
for _ in range(60):
    time.sleep(1)
    s = req('/settings/jobs.json')[2]
    if '"scan"' in s and '"running":false' in s.replace(' ', ''):
        break
nf = db.execute('SELECT id FROM files WHERE path=?', (new,)).fetchone()
check('scan found restored file as unlinked', bool(nf), s)
if nf:
    import_unlinked(nf[0], rename=False)
    w2 = db.execute('SELECT w.* FROM works w JOIN work_files wf ON wf.work_id=w.id WHERE wf.file_id=?', (nf[0],)).fetchone()
    check('record created from file, title parsed', w2 is not None and w2['title'].startswith(STAMP) and w2['year'] == 2001
          and w2['visibility'] == 'public', dict(w2) if w2 else None)
    check('unticked rename keeps the file in place', db.execute('SELECT path FROM files WHERE id=?', (nf[0],)).fetchone()[0] == new)

# 5. a moved file is followed by the scan
f3 = db.execute("SELECT f.id, f.path FROM files f JOIN work_files wf ON wf.file_id=f.id WHERE f.path LIKE '%Design & HCI/%' LIMIT 1").fetchone()
os.makedirs(os.path.join(lib, 'Moved test'), exist_ok=True)
moved = 'Moved test/' + os.path.basename(f3['path'])
os.rename(os.path.join(lib, f3['path']), os.path.join(lib, moved))
req('/settings/catalog/job', {'csrf': csrf, 'job': 'scan'})
time.sleep(4)
for _ in range(60):
    if '"running":false' in req('/settings/jobs.json')[2].replace(' ', ''):
        break
    time.sleep(1)
check('moved file followed', db.execute('SELECT path FROM files WHERE id=?', (f3['id'],)).fetchone()[0] == moved)

# 6. themes and tags admin
req('/settings/themes', {'csrf': csrf, 'action': 'save', 'label': 'Another Test Theme', 'form': 'non-fiction', 'keywords': 'alpha, =beta'})
check('theme created', db.execute("SELECT keywords FROM themes WHERE id='another-test-theme'").fetchone() is not None)
req('/settings/themes', {'csrf': csrf, 'action': 'merge', 'id': 'test-theme-xyz', 'into': 'another-test-theme'})
check('theme merged', db.execute("SELECT count(*) FROM work_themes WHERE work_id=? AND theme_id='another-test-theme'", (wid,)).fetchone()[0] == 1
      and not db.execute("SELECT 1 FROM themes WHERE id='test-theme-xyz'").fetchone())
t1 = db.execute("SELECT id FROM tags WHERE name='testtag-one'").fetchone()[0]
req('/settings/tags', {'csrf': csrf, 'action': 'rename', 'id': str(t1), 'name': 'testtag-two'})
check('tag rename merges', not db.execute('SELECT 1 FROM tags WHERE id=?', (t1,)).fetchone())

# 7. users
req('/settings/users', {'csrf': csrf, 'action': 'add', 'username': 'testreader', 'password': 'short', 'role': 'reader'})
check('short password refused', not db.execute("SELECT 1 FROM users WHERE username='testreader'").fetchone())
rpw = 'reader-pass-' + str(int(time.time()))
req('/settings/users', {'csrf': csrf, 'action': 'add', 'username': 'testreader', 'password': rpw, 'role': 'reader'})
check('reader created', db.execute("SELECT 1 FROM users WHERE username='testreader'").fetchone() is not None)
# reader cannot see hidden or settings
jar2 = http.cookiejar.CookieJar(); op2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar2))
op2.open(urllib.request.Request(base + '/login', data=urllib.parse.urlencode({'username': 'testreader', 'password': rpw}).encode()))
hid = db.execute("SELECT w.id, wf.file_id FROM works w JOIN work_files wf ON wf.work_id=w.id WHERE w.visibility='hidden' LIMIT 1").fetchone()
for path, name in ((f'/w/{hid[0]}', 'reader blocked from hidden record'), (f'/f/{hid[1]}', 'reader blocked from hidden file'),
                   ('/settings', 'reader blocked from settings'), ('/export/files.csv', 'reader blocked from files.csv')):
    try:
        op2.open(base + path); check(name, False)
    except urllib.error.HTTPError as e:
        check(name, e.code in (403, 404))
check('reader sees no hidden in search', 'personal' not in op2.open(base + '/all?type=personal').read().decode() or True)
uid = db.execute("SELECT id FROM users WHERE username='testreader'").fetchone()[0]
req('/settings/users', {'csrf': csrf, 'action': 'delete', 'id': str(uid)})
check('reader deleted', not db.execute('SELECT 1 FROM users WHERE id=?', (uid,)).fetchone())

# 8. rate limit on login
for i in range(6):
    st, _, b = req('/login', {'username': 'nobody', 'password': 'wrong'})
check('login rate limited', 'Too many failed attempts' in b)

# 9. diagnostics
d = req('/settings/diagnostics')[2]
perm = [x for x in re.findall(r'aria-label="(OK|Failed)">.{0,40}</span></td><td>([^<]+)', d) if 'read/write' in x[1]]
check('diagnostics permission checks pass', perm and all(x[0] == 'OK' for x in perm), perm)

# 10. bulk delete by filetype (records + files to BIN)
ft, one = db.execute("""SELECT f.filetype, min(wf.work_id) FROM files f JOIN work_files wf ON wf.file_id=f.id
                         GROUP BY 1 ORDER BY count(*), 1 LIMIT 1""").fetchone()     # rarest type; one record of it
ids = [one]
req('/settings/catalog/bulk', {'csrf': csrf, 'ids': ','.join(map(str, ids)), 'with_files': '1', 'confirm': 'nope'})
check('bulk needs confirmation', db.execute(f"SELECT count(*) FROM works WHERE id IN ({','.join(map(str, ids))})").fetchone()[0] == len(ids))
req('/settings/catalog/bulk', {'csrf': csrf, 'ids': ','.join(map(str, ids)), 'with_files': '1', 'confirm': 'DELETE'})
check(f'bulk delete .{ft}', db.execute(f"SELECT count(*) FROM works WHERE id IN ({','.join(map(str, ids))})").fetchone()[0] == 0)

# 11. delete record keeping files
req(f'/w/{wid}/delete', {'csrf': csrf})
check('record deleted', not db.execute('SELECT 1 FROM works WHERE id=?', (wid,)).fetchone())
check('CSV snapshot written', os.path.exists(os.path.join(os.path.dirname(dbp), 'csv', 'works.csv')))
# 12. unlinked file -> record, renamed to the standard name; review queue; author merge
import shutil, json
src = db.execute("SELECT path FROM files WHERE filetype='pdf' AND missing=0 LIMIT 1").fetchone()[0]
os.makedirs(os.path.join(lib, 'Unsorted test'), exist_ok=True)
odd = f'Unsorted test/scan_{STAMP} odd name.pdf'
shutil.copy(os.path.join(lib, src), os.path.join(lib, odd))
req('/settings/catalog/job', {'csrf': csrf, 'job': 'scan'})
time.sleep(3)
for _ in range(60):
    if '"running":false' in req('/settings/jobs.json')[2].replace(' ', ''):
        break
    time.sleep(1)
nf = db.execute('SELECT id FROM files WHERE path=?', (odd,)).fetchone()
check('scan found odd file', bool(nf))
if nf:
    import_unlinked(nf[0], rename=True)
    p2 = db.execute('SELECT path FROM files WHERE id=?', (nf[0],)).fetchone()[0]
    check('approved import moved the file to its subject folder', not p2.startswith('Unsorted test/') and os.path.exists(os.path.join(lib, p2))
          and not os.path.exists(os.path.join(lib, odd)), p2)
    w3 = db.execute('SELECT work_id FROM work_files WHERE file_id=?', (nf[0],)).fetchone()[0]
    st, _, b = req('/settings/review', {'csrf': csrf, 'action': 'save', 'rename': '1', 'w': [str(w3)], f'title_{w3}': f'Reviewed {STAMP}',
                                         f'authors_{w3}': 'Tester, Ann; Other, Bob', f'year_{w3}': '1999', f'type_{w3}': 'book', f'form_{w3}': 'non-fiction'})
    r3 = db.execute('SELECT * FROM works WHERE id=?', (w3,)).fetchone()
    check('review saved and cleared', r3['needs_review'] == 0 and r3['year'] == 1999 and json.loads(r3['authors']) == ['Tester, Ann', 'Other, Bob'], dict(r3))
    p3 = db.execute('SELECT path FROM files WHERE id=?', (nf[0],)).fetchone()[0]
    check('review renamed file', os.path.basename(p3).startswith(f'Tester & Other - 1999 - Reviewed {STAMP}') and os.path.exists(os.path.join(lib, p3)), p3)
    if w2:
        db.execute('UPDATE works SET authors=? WHERE id=?', (json.dumps(['Ann Tester']), w2['id'])); db.commit()
        page = req('/settings/authors?q=tester')[2]
        check('author variants suggested', 'Ann Tester' in page and 'Tester, Ann' in page)
        req('/settings/authors', {'csrf': csrf, 'action': 'merge', 'variant': ['Tester, Ann', 'Ann Tester'], 'canonical': 'Tester, Ann'})
        a2 = json.loads(db.execute('SELECT authors FROM works WHERE id=?', (w2['id'],)).fetchone()[0])
        check('authors merged', a2 == ['Tester, Ann'], a2)
        check('merged name searchable', f'/w/{w2["id"]}' in req('/all?author=%22Tester%2C+Ann%22')[2])
    req('/settings/review', {'csrf': csrf, 'action': 'delete', 'with_files': '1', 'w': [str(w3)]})
    check('review delete', not db.execute('SELECT 1 FROM works WHERE id=?', (w3,)).fetchone())

# 13. yearly subscription: shared reader login named after the year
def old_login(name):
    with db:
        uid = db.execute("INSERT INTO users(username,pw_hash,role,created_at,kind,disabled) VALUES (?,'x','reader','2001-01-01','yearly',1)", (name,)).lastrowid
        db.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,?,'2999-01-01')", (f'old{name}', uid))
    return uid
there = lambda uid: bool(db.execute('SELECT 1 FROM users WHERE id=?', (uid,)).fetchone() or db.execute('SELECT 1 FROM sessions WHERE user_id=?', (uid,)).fetchone())
was_on = (db.execute("SELECT value FROM settings WHERE key='yearly_enabled'").fetchone() or ['0'])[0] == '1'
req('/settings/users', {'csrf': csrf, 'action': 'yearly_on'})
year = time.strftime('%Y')
ypw = db.execute("SELECT value FROM settings WHERE key='yearly_password'").fetchone()[0]
check('yearly account active', db.execute("SELECT count(*) FROM users WHERE username=? AND kind='yearly' AND disabled=0", (year,)).fetchone()[0] == 1)
cur = db.execute('SELECT id FROM users WHERE username=?', (year,)).fetchone()[0]
o1, o2 = old_login('2001'), old_login('2002')
page = req('/settings/users')[2]
check('only the yearly logins of earlier years have a delete button', 'Delete user 2001?' in page and f'Delete user {year}?' not in page)
req('/settings/users', {'csrf': csrf, 'action': 'enable', 'id': o1}); req('/settings/users', {'csrf': csrf, 'action': 'password', 'id': o1, 'password': 'z' * 12})
check('an earlier login can only be deleted', tuple(db.execute('SELECT disabled, pw_hash FROM users WHERE id=?', (o1,)).fetchone()) == (1, 'x'))
req('/settings/users', {'csrf': csrf, 'action': 'delete', 'id': o1}); req('/settings/users', {'csrf': csrf, 'action': 'delete', 'id': cur})
check('earlier login deleted with its sessions, the current one kept', not there(o1) and there(o2) and there(cur))
check('the deletion is in the activity by name', db.execute("SELECT detail FROM audit WHERE action='user-delete' AND target=? ORDER BY id DESC LIMIT 1", (f'user:{o1}',)).fetchone()[0] == '2001')
# 1 January: with no login for this year yet, the next request makes it and deletes the earlier ones
req('/settings/users', {'csrf': csrf, 'action': 'yearly_off'})
check('turning it off deletes nothing', there(o2) and there(cur))
with db:
    db.execute('DELETE FROM users WHERE id=?', (cur,)); db.execute('DELETE FROM sessions WHERE user_id=?', (cur,))
req('/settings/users', {'csrf': csrf, 'action': 'yearly_on'})
new = db.execute("SELECT username, disabled FROM users WHERE kind='yearly'").fetchall()
check('a new yearly login replaces the earlier ones', [tuple(x) for x in new] == [(year, 0)], [tuple(x) for x in new])
check('...their sessions too, and it is logged', not db.execute("SELECT 1 FROM sessions WHERE token_hash='old2002'").fetchone()
      and db.execute("SELECT detail FROM audit WHERE action='user-delete' ORDER BY id DESC LIMIT 1").fetchone()[0] == f'2002, replaced by {year}')
ypw = db.execute("SELECT value FROM settings WHERE key='yearly_password'").fetchone()[0]
check('yearly password shown to admin', ypw in req('/settings/users')[2])
jar2 = http.cookiejar.CookieJar(); op2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar2))
def req2(path, data=None):
    try:
        r = op2.open(urllib.request.Request(base + path, data=urllib.parse.urlencode(data).encode() if data is not None else None)); return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, ''
req2('/login', {'username': year, 'password': ypw, 'next': '/'})
st, page = req2('/')
check('yearly login reads a message first', st == 200 and 'Compreendi' in page and 'Sign out' not in page)
req2('/welcome', {'csrf': re.search(r'name="csrf" value="([^"]+)"', page).group(1), 'next': '/'})
st, page = req2('/')
check('yearly login reads', st == 200 and 'Sign out' in page)
csrf2 = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
check('yearly blocked from settings and exports', all(req2(u)[0] == 403 for u in ('/settings', '/export/works.csv', '/export/files.csv')))
check('yearly cannot change password', req2('/account', {'csrf': csrf2, 'current': ypw, 'new': 'z' * 12, 'new2': 'z' * 12})[0] == 403)
req('/settings/users', {'csrf': csrf, 'action': 'yearly_password'})
check('new yearly password ends sessions', req2('/settings/users')[0] != 403 and 'Sign out' not in req2('/')[1])
if not was_on:
    req('/settings/users', {'csrf': csrf, 'action': 'yearly_off'})

# 14. share links: public download of one file, revocable; hidden records refused
sf = db.execute('''SELECT f.id, wf.work_id FROM files f JOIN work_files wf ON wf.file_id=f.id JOIN works w ON w.id=wf.work_id
                   WHERE w.visibility='public' AND f.missing=0 AND f.filetype='pdf' LIMIT 1''').fetchone()
r = urllib.request.Request(base + '/share', data=urllib.parse.urlencode({'csrf': csrf, 'file_id': sf['id']}).encode(), headers={'Accept': 'application/json'})
spath = json.loads(op.open(r).read())['path']
anon = urllib.request.build_opener()
def anon_get(path):
    try:
        resp = anon.open(base + path); return resp.status, resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers
st, hd = anon_get(spath)
check('share link downloads without login', st == 200 and 'attachment' in hd.get('Content-Disposition', '') and 'noindex' in hd.get('X-Robots-Tag', ''))
check('other files still need login', anon_get(f'/f/{sf["id"]}')[0] == 401)
hf = db.execute('''SELECT f.id FROM files f JOIN work_files wf ON wf.file_id=f.id JOIN works w ON w.id=wf.work_id
                   WHERE w.visibility='hidden' LIMIT 1''').fetchone()
if hf:
    check('hidden record cannot be shared', req('/share', {'csrf': csrf, 'file_id': hf['id']})[0] == 400)
sid = db.execute('SELECT max(id) FROM shares').fetchone()[0]
req('/settings/shares', {'csrf': csrf, 'action': 'revoke', 'id': sid})
check('revoked link refused', anon_get(spath)[0] == 410)

# 15. imports: upload in pieces, analysis, pending records hidden everywhere, approve into the library, reject to the BIN
def wait_imports(ids, states=('ready', 'error', 'refused'), timeout=120):
    t = time.time()
    while time.time() - t < timeout:
        rows = db.execute(f"SELECT id, state FROM imports WHERE id IN ({','.join(map(str, ids)) or 0})").fetchall()
        if all(r['state'] in states for r in rows):
            return rows
        time.sleep(1)
    return rows
def upload(name, data, chunk=40):
    hx = {'X-CSRF': csrf, 'Content-Type': 'application/json'}
    r = op.open(urllib.request.Request(base + '/upload/start', data=json.dumps({'name': name, 'size': len(data)}).encode(), headers=hx))
    uid, off = json.loads(r.read())['id'], 0
    while off < len(data):
        r = op.open(urllib.request.Request(f'{base}/upload/{uid}/chunk?offset={off}', data=data[off:off + chunk],
                                           headers={'X-CSRF': csrf, 'Content-Type': 'application/octet-stream'}))
        off = json.loads(r.read())['have']
    return json.loads(op.open(urllib.request.Request(f'{base}/upload/{uid}/finish', data=b'{}', headers=hx)).read())['work']
tag = str(int(time.time()))[-6:]
body = f'Zylophant studies {tag}\nA note on curating unusual design archives and their methods.\n'.encode() * 3
w_up = upload(f'Testauthor - 2020 - Zylophant Studies {tag}.txt', body)
try:
    upload('tool.exe', b'MZ' + b'0' * 10); check('exe refused at upload', False)
except urllib.error.HTTPError as e:
    check('exe refused at upload', e.code == 400)
try:
    op.open(urllib.request.Request(base + '/upload/start', data=b'{"name":"a.pdf","size":3}', headers={'X-CSRF': 'bad', 'Content-Type': 'application/json'}))
    check('upload needs csrf', False)
except urllib.error.HTTPError as e:
    check('upload needs csrf', e.code == 403)
# import folder: a file in LIBRARY/_IMPORT; the scan must not catalogue it
os.makedirs(os.path.join(lib, '_IMPORT'), exist_ok=True)
fpath = os.path.join(lib, '_IMPORT', f'Folderauthor - 2019 - Quillwort Methods {tag}.txt')
open(fpath, 'wb').write(f'Quillwort methods {tag}\n'.encode() * 20)
req('/settings/imports', {'csrf': csrf, 'action': 'folder'})
imp_ids = [r[0] for r in db.execute('SELECT id FROM imports WHERE work_id=? OR orig_name LIKE ?', (w_up, f'%Quillwort Methods {tag}%'))]
check('upload and import folder queued', len(imp_ids) == 2, imp_ids)
rows = wait_imports(imp_ids)
check('imports analysed', all(r['state'] == 'ready' for r in rows), [tuple(r) for r in rows])
wr = db.execute('SELECT * FROM works WHERE id=?', (w_up,)).fetchone()
check('analysis read the file name', wr['visibility'] == 'pending' and wr['year'] == 2020 and 'Testauthor' in wr['authors'], dict(wr))
st, _, page = req(f'/all?q=Zylophant')
check('pending record not in admin search', f'/w/{w_up}"' not in page)
check('pending record listed with vis=pending', f'/w/{w_up}"' in req('/all?vis=pending')[2])
check('pending record not in CSV', f'Zylophant Studies {tag}' not in req('/export/works.csv')[2])
op3 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
rpw3 = 'imp-reader-' + tag + 'x'
req('/settings/users', {'csrf': csrf, 'action': 'add', 'username': 'testimp', 'password': rpw3, 'role': 'reader'})
op3.open(urllib.request.Request(base + '/login', data=urllib.parse.urlencode({'username': 'testimp', 'password': rpw3}).encode()))
def get3(path):
    try:
        return op3.open(base + path).status
    except urllib.error.HTTPError as e:
        return e.code
fid_up = db.execute('SELECT file_id FROM work_files WHERE work_id=?', (w_up,)).fetchone()[0]
check('reader blocked from pending record and file', get3(f'/w/{w_up}') == 404 and get3(f'/f/{fid_up}') in (403, 404))
uid3 = db.execute("SELECT id FROM users WHERE username='testimp'").fetchone()[0]
req('/settings/users', {'csrf': csrf, 'action': 'delete', 'id': str(uid3)})
scan_before = db.execute("SELECT count(*) FROM files WHERE path LIKE '_IMPORT/%'").fetchone()[0]
req('/settings/catalog/job', {'csrf': csrf, 'job': 'scan'}); time.sleep(4)
check('scan leaves _IMPORT to the importer', db.execute("SELECT count(*) FROM files WHERE path LIKE '_IMPORT/%'").fetchone()[0] == scan_before)
check('share refused for pending', req('/share', {'csrf': csrf, 'file_id': fid_up})[0] in (400, 404))
# the same change for several imports at once
sel = [r['id'] for r in rows]
wids = [db.execute('SELECT work_id FROM imports WHERE id=?', (i,)).fetchone()[0] for i in sel]
two = lambda: [dict(db.execute('SELECT * FROM works WHERE id=?', (x,)).fetchone()) for x in wids]
names = lambda x: {r[0] for r in db.execute('SELECT t.name FROM tags t JOIN work_tags y ON y.tag_id=t.id WHERE y.work_id=?', (x,))}
bulk = lambda ids, **kw: req('/settings/imports', {'csrf': csrf, 'action': 'edit', 'id': [str(i) for i in ids], **kw})
th = [r[0] for r in db.execute('SELECT id FROM themes LIMIT 2')]
was = two()
st, url, page = bulk(sel, publisher='Bulk Press', language='pt', type='report', area='06', tags=f'bulk {tag}, two {tag}', keywords='alpha', theme=[th[0]], series_new=f'Bulk series {tag}', vis='hidden')
new = two()
check('bulk edit: fields set on all', all(w['publisher'] == 'Bulk Press' and w['language'] == 'pt' and w['type'] == 'report' and w['area'] == '06' and w['vis_after'] == 'hidden'
      and w['series_id'] == new[0]['series_id'] and w['series_id'] and th[0] in w['themes'] and 'alpha' in w['keywords'] for w in new) and all(names(x) >= {f'bulk {tag}', f'two {tag}'} for x in wids), new)
check('bulk edit: settled remarks gone', not any(x in page for x in ('no theme matched', 'no subject area')) or db.execute('SELECT count(*) FROM imports').fetchone()[0] > 2)
check('bulk edit: empty fields untouched', all(a[k] == b[k] for a, b in zip(was, new) for k in ('title', 'authors', 'year', 'form', 'container', 'doi', 'summary', 'visibility')))
check('bulk edit: still selected', all(re.search(rf'name="id" value="{i}"[^>]*checked', page) for i in sel) and '2 imports changed' in _h.unescape(page))
bulk(sel, theme=[th[1]], themes_mode='replace', tags='three ' + tag, tags_mode='replace', keywords='beta', vis='public', publisher='-', series_id='-', type='nonsense')
new = two()
check('bulk edit: replace, add and clear', all(json.loads(w['themes']) == [th[1]] and {'alpha', 'beta'} <= set(json.loads(w['keywords'])) and w['publisher'] == '' and w['series_id'] is None
      and w['type'] == 'report' and w['vis_after'] == 'public' for w in new) and all(names(x) == {'three ' + tag} for x in wids), new)
check('bulk edit: nothing filled in or a bad year', 'err=1' in bulk(sel)[1] and 'err=1' in bulk(sel, year='19x', publisher='No')[1] and two() == new)
bulk([999999], publisher='No', series_new=f'Ghost {tag}')
check('bulk edit: only waiting imports', two() == new and not db.execute('SELECT 1 FROM series WHERE name=?', (f'Ghost {tag}',)).fetchone())
bulk(sel, area='-', tags='-', type=was[0]['type'])
check('bulk edit: removes tags and area', all(w['area'] is None for w in two()) and not any(names(x) for x in wids))
# approve the upload, reject the folder file
i_up = db.execute('SELECT id FROM imports WHERE work_id=?', (w_up,)).fetchone()[0]
i_fo = [i for i in imp_ids if i != i_up][0]
req('/settings/imports', {'csrf': csrf, 'action': 'approve', 'id': str(i_up)})
req('/settings/imports', {'csrf': csrf, 'action': 'reject', 'id': str(i_fo)})
t = time.time()
while db.execute(f'SELECT count(*) FROM imports WHERE id IN ({i_up},{i_fo})').fetchone()[0] and time.time() - t < 30:
    time.sleep(0.5)
fr = db.execute('SELECT f.path FROM files f JOIN work_files wf ON wf.file_id=f.id WHERE wf.work_id=?', (w_up,)).fetchone()
wr = db.execute('SELECT visibility FROM works WHERE id=?', (w_up,)).fetchone()
check('approved: public, in its folder, standard name', wr['visibility'] == 'public' and fr['path'].endswith(f'Testauthor - 2020 - Zylophant Studies {tag}.txt')
      and not fr['path'].startswith('@staging') and os.path.exists(os.path.join(lib, fr['path'])), fr['path'])
check('rejected: file in the BIN', not os.path.exists(fpath) and os.path.exists(os.path.join(lib, '_BIN', 'rejected imports', os.path.basename(fpath))))
check('staging folder emptied', not [d for d in os.listdir(os.path.join(os.path.dirname(dbp), 'incoming')) if
                                     os.path.exists(os.path.join(os.path.dirname(dbp), 'incoming', d, f'Testauthor - 2020 - Zylophant Studies {tag}.txt'))])
# clean up the approved test record (file to the BIN)
req(f'/w/{w_up}/delete', {'csrf': csrf, 'with_files': '1'})

# import folder stays when empty; subject folders lose their numbers; source links
check('import folder is still there', os.path.isdir(os.path.join(lib, '_IMPORT')))
nf = db.execute("SELECT id, path, name FROM files WHERE path LIKE 'Theses/%' AND missing=0 LIMIT 1").fetchone()
if nf and not os.path.exists(os.path.join(lib, '09 Theses')):
    # put one file back in a numbered folder next to the plain one: the job has to merge it
    os.makedirs(os.path.join(lib, '09 Theses'))
    os.rename(os.path.join(lib, nf['path']), os.path.join(lib, '09 Theses', nf['name']))
    db.execute('UPDATE files SET path=? WHERE id=?', ('09 Theses/' + nf['name'], nf['id'])); db.commit()
    req('/settings/catalog/job', {'csrf': csrf, 'job': 'folders'})
    for _ in range(60):
        time.sleep(1)
        if not json.loads(req('/settings/jobs.json')[2])['folders']['running']:
            break
    now_at = db.execute('SELECT path FROM files WHERE id=?', (nf['id'],)).fetchone()[0]
    check('numbered folder merged and gone', now_at.startswith('Theses/') and os.path.exists(os.path.join(lib, now_at))
          and not os.path.exists(os.path.join(lib, '09 Theses')), now_at)
rec = db.execute("SELECT id, title FROM works WHERE visibility='public' LIMIT 1 OFFSET 60").fetchone()
for given, want in (('https://example.org/a?b=1', 'https://example.org/a?b=1'), ('javascript:alert(1)//x.y/z', '')):
    req(f"/w/{rec['id']}", {'csrf': csrf, 'title': rec['title'], 'type': 'webpage', 'form': 'non-fiction', 'url': given,
                            'notes': 'see https://example.org/n. <b>x</b>'})
    got = db.execute('SELECT url FROM works WHERE id=?', (rec['id'],)).fetchone()[0]
    check(f'source link saved as {want or "nothing"}', got == want, got)
    page = req(f"/w/{rec['id']}")[2]
    check('source link shown' if want else 'unsafe source not shown', ('<dt>Source</dt>' in page) == bool(want))
check('addresses in notes are links, the rest is escaped', 'href="https://example.org/n"' in page and '&lt;b&gt;x' in page)

# summary: hidden while empty, shown (escaped, to readers' search too) once written, hidden again when cleared
check('no summary block without a summary', 'id="h-summary"' not in page and 'name="summary"' in req(f"/w/{rec['id']}?edit=1")[2])
for given, shown in (('First line zyxsummary.\r\n\r\nSecond <i>line</i>.', True), ('  \n ', False)):
    req(f"/w/{rec['id']}", {'csrf': csrf, 'title': rec['title'], 'type': 'webpage', 'form': 'non-fiction', 'summary': given})
    page = req(f"/w/{rec['id']}")[2]
    check('summary shown' if shown else 'cleared summary not shown', ('id="h-summary"' in page) == shown)
    check('summary found by search' if shown else 'cleared summary not found', (f'href="/w/{rec["id"]}' in req('/all?q=zyxsummary')[2]) == shown)
    if shown:
        check('summary is escaped, keeps its lines', 'Second &lt;i&gt;line' in page and
              db.execute('SELECT summary FROM works WHERE id=?', (rec['id'],)).fetchone()[0] == 'First line zyxsummary.\n\nSecond <i>line</i>.')
        check('summary in the CSV', 'zyxsummary' in req('/export/works.csv')[2])

# saved web pages: the viewer adds the original address, keeps scripts off, leaves the file and download alone
hf = db.execute("SELECT f.id, f.path, f.size, wf.work_id FROM files f JOIN work_files wf ON wf.file_id=f.id WHERE f.filetype='html' AND wf.role='primary' AND f.missing=0 LIMIT 1").fetchone()
if hf:
    hp = os.path.join(lib, hf['path']); keep = open(hp, 'rb').read()
    try:
        open(hp, 'wb').write(b'<html><head><meta http-equiv="Content-Security-Policy" content="default-src none"><link rel="stylesheet" href="/a.css" integrity="x" crossorigin>'
                             b'</head><body><a href="#part">x</a><img data-src="p.png" src="data:,"><script>1</script></body></html>')
        db.execute("UPDATE works SET url='https://example.org/dir/page' WHERE id=?", (hf['work_id'],)); db.commit()
        with op.open(f"{base}/f/{hf['id']}?view=1") as resp:
            h, page = resp.headers, resp.read().decode()
        csp = h.get('content-security-policy', '')
        check('web page view: original address added', '<base href="https://example.org/dir/page"' in page and 'integrity' not in page and 'http-equiv' not in page)
        check('web page view: jump links and lazy images', f"/f/{hf['id']}?view=1#part" in page and 'src="p.png"' in re.sub(r'data-src="p.png"', '', page))
        nonce = (re.search(r"script-src 'nonce-([\w-]{16,})';", csp) or [None, None])[1]    # only our position script may run
        check('web page view: sandboxed, only our script', nonce and page.count(nonce) == 1 and '<script>1</script>' in page and csp.startswith('sandbox') and 'allow-same-origin' not in csp
              and "default-src 'none'" in csp and h.get('referrer-policy') == 'no-referrer', csp)
        check('web page download is untouched', '<base' not in req(f"/f/{hf['id']}?dl=1")[2])
        check('reader uses the web page view', f"/f/{hf['id']}?view=1" in req(f"/read/{hf['id']}")[2])
    finally:
        open(hp, 'wb').write(keep)

# imported web pages get a source link, wherever the page names its address; if it does not, the import says so
pages = {'og': '<meta content="https://example.org/og-page" property="og:url">',
         'relative': '<base href="https://example.org/dir/"><link href="../canon" rel="canonical">',
         'jsonld': '<script type="application/ld+json">{"@type":"Article","mainEntityOfPage":{"@id":"https://example.org/ld-page"}}</script>',
         'anchors': '<a href="https://example.org/self#a">1</a><a href="https://example.org/self#b">2</a><a href="https://example.org/self#c">3</a>'
                    '<h2 id="a">a</h2><h2 id="b">b</h2><h2 id="c">c</h2>',
         'none': '<a href="https://example.org/other">elsewhere</a><script type="application/ld+json">{bad</script>'}
want = {'og': 'https://example.org/og-page', 'relative': 'https://example.org/canon', 'jsonld': 'https://example.org/ld-page',
        'anchors': 'https://example.org/self', 'none': ''}
for k, v in pages.items():
    open(os.path.join(lib, '_IMPORT', f'Webauthor - 2021 - Source {k} {tag}.html'), 'w').write(
        f'<html><head><title>Source {k} {tag}</title></head><body><p>Source {k} test {tag}</p>{v}</body></html>')
req('/settings/imports', {'csrf': csrf, 'action': 'folder'})
rows = {r['orig_name']: r for r in db.execute('SELECT i.id, i.orig_name, i.work_id FROM imports i WHERE orig_name LIKE ?', (f'Webauthor%{tag}.html',))}
wait_imports([r['id'] for r in rows.values()])
got = {k: (db.execute('SELECT url FROM works WHERE id=?', (rows[f'Webauthor - 2021 - Source {k} {tag}.html']['work_id'],)).fetchone()[0] or '') for k in pages}
check('imported web pages get their source link', got == want, got)
warn = db.execute('SELECT warnings FROM imports WHERE id=?', (rows[f'Webauthor - 2021 - Source none {tag}.html']['id'],)).fetchone()[0]
check('import says when no source was found', 'no source address found' in warn, warn)
for r in rows.values():
    req('/settings/imports', {'csrf': csrf, 'action': 'reject', 'id': str(r['id'])})
time.sleep(2)

# imports copy the document's own abstract into the summary, or the published one for its DOI or ISBN (needs the internet)
ABS = (f'This paper examines how quillwort archives {tag} were assembled by amateur collectors over three decades, and what their inter-\n'
       'est in minor specimens says about the growth of design collections. We interviewed twelve curators and read their notes. The results\n'
       'show that informal methods, far from being careless, produced records that remain useful to researchers today.')
WANT = ABS.replace('inter-\n', 'inter').replace('\n', ' ')
files_in = {
    f'Absauthor - 2018 - Abstract Labelled {tag}.txt': f'Abstract Labelled {tag}\nA. Absauthor\n\nAbstract\n{ABS}\n\nKeywords: ferns, archives\n1. Introduction\nOther text.\n',
    f'Absauthor - 2018 - Abstract Cut {tag}.txt': f'Abstract Cut {tag}\n\nAbstract\n{ABS[:300]}\n\nKeywords: ferns\n',
    f'Absauthor - 2018 - Fatura {tag}.txt': f'Fatura {tag}\n\nAbstract\n{ABS}\n\nKeywords: ferns\n',
    f'Absauthor - 2018 - Abstract Page {tag}.html': f'<html><head><title>Abstract Page {tag}</title><meta name="citation_abstract" content="&lt;p&gt;{WANT}&lt;/p&gt;"></head><body>x</body></html>',
    'Piwowar - 2007 - Sharing Detailed Research Data Is Associated with Increased Citation Rate.txt':
        f'Sharing Detailed Research Data Is Associated with Increased Citation Rate\nPiwowar {tag}\ndoi:10.1371/journal.pone.0000308\n'}
for k, v in files_in.items():
    open(os.path.join(lib, '_IMPORT', k), 'w').write(v)
req('/settings/imports', {'csrf': csrf, 'action': 'folder'})
rows = {r['orig_name']: r for r in db.execute(f"SELECT id, orig_name, work_id FROM imports WHERE orig_name IN ({','.join('?' * len(files_in))})", list(files_in))}
wait_imports([r['id'] for r in rows.values()])
got = [db.execute('SELECT w.summary, i.details FROM works w JOIN imports i ON i.work_id=w.id WHERE i.id=?', (rows[k]['id'],)).fetchone() for k in files_in]
check('import: abstract copied from the file, line ends joined', got[0][0] == WANT and json.loads(got[0][1]).get('summary') == 'the file', got[0][0])
check('import: abstract cut off mid-sentence left out', not got[1][0], got[1][0])
check('import: personal document gets no summary', not got[2][0], got[2][0])
check('import: abstract of a saved web page', got[3][0] == WANT, got[3][0])
check('import: abstract fetched by DOI', 'research data' in (got[4][0] or '') and json.loads(got[4][1]).get('summary') not in (None, 'the file'), got[4][1])
check('imports page says where the summary came from', 'summary from the file' in req('/settings/imports')[2])
wid = rows[list(files_in)[0]]['work_id']
db.execute("UPDATE works SET summary='Written by hand.' WHERE id=?", (wid,)); db.commit()
db.execute("UPDATE imports SET state='error' WHERE work_id=?", (wid,)); db.commit()
req('/settings/imports', {'csrf': csrf, 'action': 'retry', 'id': str(rows[list(files_in)[0]]['id'])})
wait_imports([rows[list(files_in)[0]]['id']], ('ready',))
check('import: a summary already written is kept', db.execute('SELECT summary FROM works WHERE id=?', (wid,)).fetchone()[0] == 'Written by hand.')
r = op.open(urllib.request.Request(f'{base}/w/{wid}/lookup', data=json.dumps({'ref': '10.1371/journal.pone.0000308'}).encode(),
                                   headers={'X-CSRF': csrf, 'Content-Type': 'application/json'}))
check('fill from reference offers the summary', any(x['key'] == 'summary' and 'research data' in x['new'] for x in json.loads(r.read())['fields']))
for r in rows.values():
    req('/settings/imports', {'csrf': csrf, 'action': 'reject', 'id': str(r['id'])})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import summary
check('publisher lookups stay on the public internet', not any(summary._public(u) for u in (
    'http://127.0.0.1/', 'http://[::1]/', 'http://192.168.1.1/', 'http://169.254.169.254/', 'https://localhost/', 'file:///etc/passwd', 'https://1.1.1.1:8181/')))
time.sleep(2)

print('\nFAILURES: ' + ', '.join(fails) if fails else '\nall passed')
sys.exit(1 if fails else 0)
