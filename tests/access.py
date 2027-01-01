"""Permissions, profiles and the exceptions of single users, against a DEV instance on a throwaway library copy.
python tests/access.py URL ADMIN PASSWORD DB_PATH LIBRARY_ROOT"""
import http.cookiejar, json, os, re, secrets, sqlite3, sys, urllib.error, urllib.parse, urllib.request

base, user, pw, dbp, lib = sys.argv[1].rstrip('/'), *sys.argv[2:6]
assert 'scratchpad' in lib or 'test' in lib, 'refusing: LIBRARY_ROOT does not look like a test copy'
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import access
con = sqlite3.connect(dbp, timeout=20); con.row_factory = sqlite3.Row
one = lambda q, *a: con.execute(q, a).fetchone()
fails, tag = [], secrets.token_hex(3)


def put(sql, *a):
    with con:
        return con.execute(sql, a).lastrowid


def check(name, cond, info=''):
    print('ok  ' if cond else 'FAIL', name, info if not cond else '')
    if not cond:
        fails.append(name)


class Client:
    def __init__(self, name, password):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ''
        self.post('/login', username=name, password=password, next='/all')
        self.csrf = re.search(r'name="csrf" value="([^"]+)"', self.get('/all')[1]).group(1)

    def _open(self, r):
        try:
            with self.op.open(r, timeout=60) as x:
                return x.status, x.read().decode('utf-8', 'replace'), x.geturl()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode('utf-8', 'replace'), e.geturl()

    def get(self, p):
        return self._open(base + p)

    def post(self, p, **d):
        pairs = [(k, x) for k, v in {'csrf': self.csrf, **d}.items() for x in (v if isinstance(v, (list, tuple, set, frozenset)) else [v])]
        return self._open(urllib.request.Request(base + p, urllib.parse.urlencode(pairs).encode()))


admin = Client(user, pw)
name, upw = f'acc{tag}', secrets.token_hex(8)

# ---- profiles
admin.post('/settings/profiles/new', name=f'Empty {tag}')
key = one('SELECT key FROM profiles WHERE name=?', f'Empty {tag}')[0]
check('a profile can have no permissions', access.json.loads(one('SELECT perms FROM profiles WHERE key=?', key)[0]) == [])
check('same name refused', 'err=1' in admin.post('/settings/profiles/new', name=f'empty {tag}')[2] and 'err=1' in admin.post('/settings/profiles/new', name='Reader')[2])
check('no name refused', 'err=1' in admin.post('/settings/profiles/new', name=' ')[2])
admin.post('/settings/users', action='add', username=name, password=upw, role=key)
uid = one('SELECT id FROM users WHERE username=?', name)[0]
u = Client(name, upw)
check('the yearly profile cannot be given to an account', (admin.post('/settings/users', action='role', id=uid, role='yearly'), one('SELECT role FROM users WHERE id=?', uid)[0])[1] == key)


def give(*perms):
    return admin.post(f'/settings/profiles/{key}', name=f'Empty {tag}', perm=perms)


# ---- each permission opens its own pages, and only these
w = one("""SELECT w.id, wf.file_id FROM works w JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary' JOIN files f ON f.id=wf.file_id
           WHERE w.visibility='public' AND f.filetype='pdf' AND f.missing=0 LIMIT 1""")
wid, fid = w
pages = {p: '/' + p for p in ('authors', 'themes', 'tags', 'series', 'folders', 'reading')}
pages |= {'export': '/export/works.csv', 'download': f'/f/{fid}?dl=1', 's_upload': '/settings/catalog', 's_folder': '/settings/catalog', 's_create': '/settings/catalog'}
pages |= {'s_' + s: '/settings/' + s for s in ('imports', 'review', 'unlinked', 'missing', 'filetypes', 'export', 'shares', 'maintenance', 'bin', 'authors', 'themes',
                                               'tags', 'diagnostics', 'log', 'activity', 'options')}
pages['s_signins'] = '/settings/users/signins'
check('every permission is covered', access.ALL - set(pages) == {'dashboard', 'filenames', 'private', 'edit', 'files', 'delete', 'share'}, access.ALL - set(pages))
ok = lambda p: u.get(p)[0] == 200
check('nothing given: the catalog and records only', ok('/all') and ok(f'/w/{wid}') and ok(f'/read/{fid}') and not [p for p in set(pages.values()) if ok(p)], [p for p in set(pages.values()) if ok(p)])
check('nothing given: the first page is Everything', u.get('/')[2].endswith('/all') and 'href="/settings"' not in u.get('/all')[1] and u.get('/settings')[0] == 403)
bad = []
for k, path in pages.items():
    with_needs = {k}
    while access.NEEDS[max(with_needs, key=lambda x: access.NEEDS[x] is not None and access.NEEDS[x] not in with_needs)] not in (None, *with_needs):
        with_needs |= {access.NEEDS[x] for x in with_needs if access.NEEDS[x]}
    give(*with_needs)
    open_ = {p for p in set(pages.values()) if ok(p)}
    if open_ != {pages[x] for x in with_needs if x in pages}:
        bad.append((k, open_))
    nav = u.get('/settings' if k.startswith('s_') else '/all')[1]
    if k.startswith('s_') and [h for h in re.findall(r'<li><a href="(/settings/[^"?]+)"', nav) if not ok(h)]:
        bad.append((k, 'menu shows a closed page'))
check('each permission opens its own pages and no other', not bad, bad)

# ---- acting needs the permission as well
POSTS = {'s_maintenance': [('/settings/catalog/job', dict(job='none'))], 's_missing': [('/settings/catalog/missing', dict(file_id=999999999))],
         's_unlinked': [('/settings/catalog/unlinked', {})], 'delete': [('/settings/catalog/bulk', {}), (f'/w/{wid}/delete', {})], 's_bin': [('/settings/bin/empty', {})],
         's_options': [('/settings/catalog/options', {}), ('/settings/options/reminder', {})], 's_shares': [('/settings/shares', {})], 's_themes': [('/settings/themes', {})],
         's_tags': [('/settings/tags', {})], 's_log': [('/settings/diagnostics/clear', {})], 's_review': [('/settings/review', {})], 's_authors': [('/settings/authors', {})],
         's_imports': [('/settings/imports', dict(action='approve'))], 's_folder': [('/settings/imports', dict(action='folder'))], 's_create': [('/new', dict(title='x'))],
         'share': [('/share', dict(file_id=fid))], 'edit': [(f'/w/{wid}', dict(title='x')), (f'/w/{wid}/lookup', {}), (f'/w/{wid}/cover', {})],
         'files': [(f'/w/{wid}/files', dict(action='rename_all')), (f'/w/{wid}/main', dict(file_id=fid))], 's_upload': [('/upload/start', {})], 'reading': [('/reading', dict(action='read'))]}
bad = []
for k, calls in POSTS.items():
    give(*(access.ALL - {k}))
    bad += [(k, p) for p, d in calls if u.post(p, **d)[0] != 403]
check('without its permission no action works, even with all others', not bad and len(POSTS) == 20, bad)
give(*access.ALL)
bad = [p for m, p, d in (('G', '/settings/users', {}), ('G', '/settings/users/new', {}), ('G', '/settings/profiles', {}), ('G', f'/settings/profiles/{key}', {}), ('G', f'/settings/users/{uid}/access', {}),
                         ('P', '/settings/users', dict(action='role', id=uid, role='admin')), ('P', '/settings/profiles/new', dict(name='z')), ('P', f'/settings/profiles/{key}', dict(action='delete')),
                         ('P', f'/settings/users/{uid}/access', dict(role=key))) if (u.get(p) if m == 'G' else u.post(p, **d))[0] != 403]
check('accounts and profiles only for administrators, whatever the profile gives', not bad and one('SELECT role FROM users WHERE id=?', uid)[0] == key, bad)

# ---- a permission that needs another
c, page, url = give('s_bin', 'folders', 'series')
check('left out without what it needs, and said so', access.json.loads(one('SELECT perms FROM profiles WHERE key=?', key)[0]) == ['series'] and 'Left out' in page and 'err=1' in url, page[:0])

# ---- an editor who may not see hidden records
give('edit', 'files', 'delete', 's_create')
hid = put("INSERT INTO works(citekey,type,title,authors,form,visibility) VALUES (?,'personal',?,'[]','non-fiction','hidden')", f'h{tag}', f'Zzhidden{tag}')
ppath = f'Personal/zz{tag}.pdf'; os.makedirs(os.path.join(lib, 'Personal'), exist_ok=True)
open(os.path.join(lib, ppath), 'wb').write(b'%PDF-1.4 test')
hf = put("INSERT INTO files(path,name,ext,filetype,size,missing,date_added) VALUES (?,?,'pdf','pdf',13,0,'2026-01-01')", ppath, f'zz{tag}.pdf')
put("INSERT INTO work_files(work_id,file_id,role) VALUES (?,?,'primary')", hid, hf)
tid = put('INSERT INTO tags(name) VALUES (?)', f'zztag{tag}'); put('INSERT INTO work_tags VALUES (?,?)', hid, tid)
mine = re.search(r'/w/(\d+)\?edit=1', u.post('/new', title=f'Mine {tag}', file_id=hf)[2]).group(1)
still = lambda: one('SELECT work_id FROM work_files WHERE file_id=?', hf)[0] == hid
check('a new record cannot take a hidden file', still())
u.post(f'/w/{mine}/files', action='attach', path=ppath, role='primary'); u.post(f'/w/{mine}/files', action='attach', path=ppath.lower(), role='primary')
check('a hidden file cannot be attached', still() and not one('SELECT 1 FROM work_files WHERE work_id=?', mine))
check('a file of another record cannot be moved to the BIN', u.post(f'/w/{mine}/files', action='bin', file_id=hf)[0] == 404 and os.path.exists(os.path.join(lib, ppath)))
check('a hidden record stays closed', u.get(f'/w/{hid}')[0] == 404 and u.post(f'/w/{hid}', title='x')[0] == 404 and u.post(f'/w/{hid}/delete')[0] == 404 and u.get(f'/read/{hf}')[0] == 404)
ed = u.get(f'/w/{mine}?edit=1')[1]
check('the form has no notes, visibility or hidden names', 'id="edit-form"' in ed and 'name="notes"' not in ed and 'name="hidden"' not in ed and f'zztag{tag}' not in ed and 'Delete record' in ed)
put("UPDATE works SET notes='kept' WHERE id=?", mine)
u.post(f'/w/{mine}', title=f'Changed {tag}', notes='x', hidden='on')
r = one('SELECT title, notes, visibility FROM works WHERE id=?', mine)
check('saved without touching notes and visibility', tuple(r) == (f'Changed {tag}', 'kept', 'public'), tuple(r))

# ---- what a record shows
give()
rec = u.get(f'/w/{wid}')[1]; path = one('SELECT path FROM files WHERE id=?', fid)[0]
import html
check('no file name, download, status or edit', html.escape(path, quote=False) not in html.unescape(rec).replace('&', '&amp;') and '?dl=1' not in rec and 'class="status' not in rec and '?edit=1' not in rec)
check('the reader without a name or download', os.path.basename(path) not in html.unescape(u.get(f'/read/{fid}')[1]) and '?dl=1' not in u.get(f'/read/{fid}')[1] and 'data-track' not in u.get(f'/read/{fid}')[1])
give('export')
check('the CSV leaves file names out as well', 'primary_file,' not in u.get('/export/works.csv')[1].split('\n')[0] and 'notes' not in u.get('/export/works.csv')[1].split('\n')[0])

# ---- exceptions of one user
put("UPDATE users SET role='reader' WHERE id=?", uid)
acc = f'/settings/users/{uid}/access'
base_r = access.BUILTIN['reader'][1]
admin.post(acc, role='reader', perm=(base_r - {'series'}) | {'s_tags'})
check('only the differences are stored', access.json.loads(one('SELECT access FROM users WHERE id=?', uid)[0]) == {'s_tags': True, 'series': False}, one('SELECT access FROM users WHERE id=?', uid)[0])
check('they apply at once', ok('/settings/tags') and not ok('/series') and ok('/authors') and not ok('/settings/themes'))
check('shown with the account', '2 exceptions' in admin.get('/settings/users')[1])
admin.post('/settings/users', action='role', id=uid, role='contributor')
check('kept when the profile changes', ok('/settings/tags') and ok('/settings/themes') and not ok('/series'))
check('a form from before the change is refused', 'err=1' in admin.post(acc, role='reader', perm=[])[2] and not ok('/series') and ok('/settings/themes'))
admin.post(acc, role='contributor', action='reset')
check('back to the profile', one('SELECT access FROM users WHERE id=?', uid)[0] is None and ok('/series'))
put("UPDATE users SET access='garbage' WHERE id=?", uid)
check('unreadable exceptions take everything away', not ok('/series') and not ok('/settings') and ok('/all'))
put('UPDATE users SET access=NULL WHERE id=?', uid)
mid = one('SELECT id FROM users WHERE username=?', user)[0]
admin.post(f'/settings/users/{mid}/access', role='admin', perm=[])
check('an administrator keeps everything', admin.get('/settings/options')[0] == 200 and one('SELECT access FROM users WHERE id=?', mid)[0] is None)
check('changes are in the activity', one("SELECT count(*) FROM audit WHERE action='user-access' AND target=? AND detail LIKE ?", f'user:{uid}', f'%{name}%')[0] == 2)

# ---- the built-in profiles
before = [tuple(x) for x in con.execute("SELECT * FROM profiles WHERE key IN ('reader','contributor','yearly','admin')")]
put("DELETE FROM profiles WHERE key IN ('reader','yearly')"); put("UPDATE users SET role='reader' WHERE id=?", uid)
admin.post('/settings/profiles/reader', name='Other', perm=base_r - {'tags'})
check('a built-in profile can be changed, not renamed', not ok('/tags') and ok('/themes') and access.BUILTIN['reader'][0] in admin.get('/settings/profiles')[1] and '(changed)' in admin.get('/settings/profiles')[1])
admin.post('/settings/profiles/reader', action='delete')
check('...and put back', ok('/tags') and not one("SELECT 1 FROM profiles WHERE key='reader'"))
admin.post('/settings/profiles/yearly', perm=access.ALL)
check('the yearly profile never gets more than it may', set(access.json.loads(one("SELECT perms FROM profiles WHERE key='yearly'")[0])) == access.YEARLY_MAX)
put("UPDATE users SET kind='yearly' WHERE id=?", uid); put('UPDATE sessions SET welcomed=1 WHERE user_id=?', uid)
check('the yearly login follows its profile', ok('/folders') and ok('/export/works.csv') and not ok('/reading') and not ok('/settings'))
admin.post('/settings/profiles/yearly', action='delete')
check('...by default without folders, dashboard, names and export', not ok('/folders') and not ok('/export/works.csv') and u.get('/')[2].endswith('/all') and ok('/tags'))
put("UPDATE users SET kind='' WHERE id=?", uid)
check('the administrator profile cannot be changed', 'err=1' in admin.post('/settings/profiles/admin', perm=[])[2])

# ---- deleting a profile
put('UPDATE users SET role=? WHERE id=?', key, uid)
check('a profile in use cannot be deleted', 'err=1' in admin.post(f'/settings/profiles/{key}', action='delete')[2] and one('SELECT 1 FROM profiles WHERE key=?', key))
put("UPDATE users SET role='reader' WHERE id=?", uid)
admin.post(f'/settings/profiles/{key}', action='delete')
check('an unused one can', not one('SELECT 1 FROM profiles WHERE key=?', key))
put('UPDATE users SET role=? WHERE id=?', key, uid)
check('an account whose profile is gone has only the catalog', ok('/all') and not ok('/tags') and admin.get('/settings/users')[0] == 200 and admin.get(acc)[0] == 200)

for row in before:
    put('INSERT OR REPLACE INTO profiles VALUES (?,?,?)', *row)
admin.post('/settings/users', action='delete', id=uid)
for q, a in (('works WHERE id=?', hid), ('works WHERE id=?', mine), ('work_files WHERE work_id=?', hid), ('work_tags WHERE work_id=?', hid), ('tags WHERE id=?', tid), ('files WHERE id=?', hf)):
    put('DELETE FROM ' + q, a)
os.remove(os.path.join(lib, ppath))
print('\nFAILURES: ' + ', '.join(fails) if fails else '\nall passed')
sys.exit(bool(fails))
