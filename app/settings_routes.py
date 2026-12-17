"""Settings section (administrators): catalog, themes & tags, users, diagnostics, activity."""
import json, os, platform, re, shutil, sqlite3, subprocess, sys
from urllib.parse import quote
from fastapi import Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from . import auth, config, db, files, jobs, search
from .db import jl


def back(url, msg):
    return RedirectResponse(f"{url}{'&' if '?' in url else '?'}msg={quote(msg)}", 303)


def register(app, tpl, ctx, need_admin, audit, bust_nav):

    def page(request, name, **kw):
        need_admin(request)
        return tpl.TemplateResponse(request, f'settings/{name}.html',
                                    ctx(request, section=name, msg=request.query_params.get('msg'), jobs=jobs.STATE, **kw))

    # ------------------------------------------------------------ overview
    @app.get('/settings', response_class=HTMLResponse)
    def s_index(request: Request):
        con = db.get()
        stats = dict(
            works=con.execute('SELECT count(*) FROM works').fetchone()[0],
            hidden=con.execute("SELECT count(*) FROM works WHERE visibility='hidden'").fetchone()[0],
            review=con.execute('SELECT count(*) FROM works WHERE needs_review=1').fetchone()[0],
            files=con.execute('SELECT count(*) FROM files').fetchone()[0],
            unlinked=con.execute('SELECT count(*) FROM files WHERE id NOT IN (SELECT file_id FROM work_files)').fetchone()[0],
            missing=con.execute('SELECT count(*) FROM files WHERE missing=1').fetchone()[0],
            users=con.execute('SELECT count(*) FROM users').fetchone()[0],
            errors=con.execute("SELECT count(*) FROM app_log WHERE level IN ('ERROR','CRITICAL') AND at > datetime('now','-7 days')").fetchone()[0],
        )
        return page(request, 'index', stats=stats)

    # ------------------------------------------------------------ catalog
    @app.get('/settings/catalog', response_class=HTMLResponse)
    def s_catalog(request: Request):
        con = db.get()
        unlinked = con.execute('''SELECT * FROM files WHERE id NOT IN (SELECT file_id FROM work_files)
                                  ORDER BY date_added DESC LIMIT 300''').fetchall()
        missing = con.execute('''SELECT f.*, wf.work_id, w.title FROM files f LEFT JOIN work_files wf ON wf.file_id=f.id
                                 LEFT JOIN works w ON w.id=wf.work_id WHERE f.missing=1 ORDER BY f.path LIMIT 300''').fetchall()
        fts = con.execute('''SELECT f.filetype, count(*) n, sum(f.size) size, count(DISTINCT wf.work_id) works
                             FROM files f LEFT JOIN work_files wf ON wf.file_id=f.id GROUP BY f.filetype ORDER BY n DESC''').fetchall()
        last = json.loads(db.setting('last_scan') or 'null')
        return page(request, 'catalog', unlinked=unlinked, missing=missing, fts=fts, last_scan=last, bin=jobs.bin_summary(),
                    types=config.TYPES, sentence=db.setting('cite_sentence_case', '1'))

    @app.post('/settings/catalog/job')
    def s_job(request: Request, job: str = Form('')):
        need_admin(request)
        fns = {'scan': jobs.scan, 'covers': jobs.covers, 'themes': jobs.assign_themes, 'csv': jobs.write_csv,
               'reindex': lambda: (db.reindex_all(db.connect()), 'search index rebuilt')[1]}
        if job == 'covers-retry':
            n = jobs.clear_failed_covers()
            job = 'covers'
        if job not in fns:
            return back('/settings/catalog', 'Unknown job')
        started = jobs.start(job, fns[job])
        audit(request, 'job', job, '')
        bust_nav()
        return back('/settings/catalog', f'{job}: started' if started else f'{job}: already running')

    @app.get('/settings/jobs.json')
    def s_jobs(request: Request):
        need_admin(request)
        return JSONResponse(jobs.STATE)

    @app.post('/settings/catalog/missing')
    def s_missing(request: Request, action: str = Form(''), file_id: int = Form(0)):
        """Forget catalog entries for files that are gone from disk."""
        need_admin(request)
        con = db.get()
        ids = [file_id] if file_id else [r[0] for r in con.execute('SELECT id FROM files WHERE missing=1')]
        with db.tx() as c:
            for fid in ids:
                wids = [r[0] for r in c.execute('SELECT work_id FROM work_files WHERE file_id=?', (fid,))]
                c.execute('DELETE FROM work_files WHERE file_id=?', (fid,))
                c.execute('DELETE FROM files WHERE id=? AND missing=1', (fid,))
                c.execute('DELETE FROM file_text WHERE file_id=?', (fid,))
                for wid in wids:
                    db.refresh_work_derived(c, wid)
                    c.execute('UPDATE works SET needs_review=1 WHERE id=? AND NOT EXISTS (SELECT 1 FROM work_files WHERE work_id=?)', (wid, wid))
        audit(request, 'forget-missing', 'files', f'{len(ids)} entries')
        bust_nav()
        return back('/settings/catalog', f'{len(ids)} missing file entries removed from the catalog (records without files are marked for review)')

    @app.post('/settings/catalog/unlinked')
    async def s_unlinked(request: Request):
        """Unlinked files: make a record for each selected file, attach to a record, or move to the BIN."""
        need_admin(request)
        f = await request.form()
        ids = [search.to_int(x) for x in f.getlist('file') if search.to_int(x)]
        action = f.get('action')
        con = db.get()
        n = 0
        if action == 'records':
            for fid in ids:
                fr = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
                if not fr:
                    continue
                stem = os.path.splitext(fr['name'])[0]
                m = re.match(r'^(?P<a>[^-]+?) - (?P<y>\d{4}|n\.d\.) - (?P<t>.+)$', stem)
                title, authors, year = (m.group('t'), [m.group('a').strip()], search.to_int(m.group('y'))) if m else (stem, [], None)
                with db.tx() as c:
                    wid = c.execute('''INSERT INTO works(citekey,type,title,authors,year,form,visibility,needs_review,date_added,updated_at,notes)
                        VALUES (?,?,?,?,?,?,?,1,?,?,?)''', (f'new{fid}', 'other', title, json.dumps(authors, ensure_ascii=False), year,
                        'non-fiction', 'public', fr['date_added'] or auth.now(), auth.now(), 'created from an unlinked file')).lastrowid
                    c.execute("INSERT INTO work_files(work_id,file_id,role) VALUES (?,?,'primary')", (wid, fid))
                    db.refresh_work_derived(c, wid); db.reindex(c, wid)
                n += 1
            audit(request, 'records-from-files', 'files', f'{n} records')
            msg = f'{n} records created and marked for review'
        elif action == 'attach':
            wid = search.to_int(f.get('work_id'))
            if not wid or not con.execute('SELECT 1 FROM works WHERE id=?', (wid,)).fetchone():
                return back('/settings/catalog', 'Give the id of an existing record (the number in its address /w/…)')
            with db.tx() as c:
                for fid in ids:
                    c.execute("INSERT OR IGNORE INTO work_files(work_id,file_id,role) VALUES (?,?,'alternative')", (wid, fid)); n += 1
                db.refresh_work_derived(c, wid); db.reindex(c, wid)
            audit(request, 'attach-files', f'work:{wid}', f'{n} files')
            msg = f'{n} files attached to record {wid}'
        elif action == 'bin':
            for fid in ids:
                fr = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
                try:
                    dst = files.move_to_bin(fr['path'], 'unlinked files')
                except OSError as e:
                    continue
                with db.tx() as c:
                    c.execute('''INSERT INTO removed_files(path,name,sha256,size,date_added,reason,moved_to,removed_at)
                                 VALUES (?,?,?,?,?,?,?,?)''', (fr['path'], fr['name'], fr['sha256'], fr['size'], fr['date_added'], 'unlinked', str(dst), auth.now()))
                    c.execute('DELETE FROM files WHERE id=?', (fid,)); c.execute('DELETE FROM file_text WHERE file_id=?', (fid,))
                n += 1
            audit(request, 'bin-unlinked', 'files', f'{n} files')
            msg = f'{n} files moved to the BIN'
        else:
            msg = 'Nothing selected'
        bust_nav()
        return back('/settings/catalog', msg)

    @app.get('/settings/catalog/bulk', response_class=HTMLResponse)
    def s_bulk_preview(request: Request):
        """Preview a bulk delete for the filters in the query string (e.g. ?ft=djvu)."""
        need_admin(request)
        p = {k: v for k, v in ctx(request)['params'].items()}
        ids = search.ids(p, True)
        rows = db.get().execute(f"SELECT id, title, year, primary_filetype FROM works WHERE id IN ({','.join(map(str, ids)) or 0}) ORDER BY title LIMIT 200").fetchall()
        nfiles = db.get().execute(f"SELECT count(*) FROM work_files WHERE work_id IN ({','.join(map(str, ids)) or 0})").fetchone()[0]
        return page(request, 'bulk', ids=ids, rows=rows, nfiles=nfiles, query=ctx(request)['qs'](p))

    @app.post('/settings/catalog/bulk')
    async def s_bulk(request: Request):
        need_admin(request)
        f = await request.form()
        ids = [search.to_int(x) for x in (f.get('ids') or '').split(',') if search.to_int(x)]
        if (f.get('confirm') or '').strip().upper() != 'DELETE':
            return back('/settings/catalog', 'Bulk delete cancelled: type DELETE to confirm')
        moved = jobs.delete_works(ids, with_files=bool(f.get('with_files')), user=request.state.user['username'])
        audit(request, 'bulk-delete', 'works', {'ids': ids[:500], 'count': len(ids), 'files_to_bin': moved})
        bust_nav()
        return back('/settings/catalog', f'{len(ids)} records deleted, {moved} files moved to the BIN')

    @app.get('/settings/bin/{group}', response_class=HTMLResponse)
    def s_bin_group(request: Request, group: str):
        need_admin(request)
        if '/' in group or group.startswith('.'):
            return back('/settings/catalog', 'Invalid folder')
        return page(request, 'bin', group=group, items=jobs.bin_list(group))

    @app.post('/settings/bin/empty')
    def s_bin_empty(request: Request, group: str = Form(''), confirm: str = Form('')):
        need_admin(request)
        if confirm.strip().upper() != 'EMPTY':
            return back('/settings/catalog', 'Not emptied: type EMPTY to confirm')
        if group and ('/' in group or group.startswith('.')):
            return back('/settings/catalog', 'Invalid folder')
        n = jobs.empty_bin(group or None)
        audit(request, 'empty-bin', group or 'all', f'{n} files permanently deleted')
        return back('/settings/catalog', f'{n} files permanently deleted from the BIN')

    @app.post('/settings/catalog/options')
    def s_options(request: Request, site_title: str = Form(''), cite_sentence_case: str = Form('0')):
        need_admin(request)
        if site_title.strip():
            db.set_setting('site_title', site_title.strip()[:60])
        db.set_setting('cite_sentence_case', '1' if cite_sentence_case == '1' else '0')
        audit(request, 'options', 'settings', {'site_title': site_title, 'cite_sentence_case': cite_sentence_case})
        return back('/settings/catalog', 'Options saved')

    # ------------------------------------------------------------ themes and tags
    @app.get('/settings/themes', response_class=HTMLResponse)
    def s_themes(request: Request):
        con = db.get()
        themes = con.execute('''SELECT t.*, (SELECT count(*) FROM work_themes wt WHERE wt.theme_id=t.id) n FROM themes t
                                ORDER BY t.form DESC, t.label''').fetchall()
        unthemed = con.execute("SELECT count(*) FROM works WHERE id NOT IN (SELECT work_id FROM work_themes) AND visibility='public'").fetchone()[0]
        return page(request, 'themes', themes=themes, unthemed=unthemed, edit=request.query_params.get('edit'))

    @app.get('/settings/tags', response_class=HTMLResponse)
    def s_tags(request: Request):
        tags = db.get().execute('''SELECT t.*, (SELECT count(*) FROM work_tags wt WHERE wt.tag_id=t.id) n FROM tags t
                                 ORDER BY t.name COLLATE NOCASE''').fetchall()
        return page(request, 'tags', tags=tags)

    @app.post('/settings/themes')
    async def s_themes_post(request: Request):
        need_admin(request)
        f = await request.form()
        g = lambda k: (f.get(k) or '').strip()
        action, tid = g('action'), g('id')
        with db.tx() as c:
            if action == 'save':
                kws = [k.strip().lower() for k in re.split(r'[,\n]', g('keywords')) if k.strip()]
                if not tid:
                    tid = re.sub(r'[^a-z0-9]+', '-', g('label').lower()).strip('-')[:40]
                    if not tid:
                        return back('/settings/themes', 'A theme needs a name')
                c.execute('''INSERT INTO themes(id,label,form,keywords) VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                             label=excluded.label, form=excluded.form, keywords=excluded.keywords''',
                          (tid, g('label') or tid, g('form') if g('form') in config.FORMS else 'non-fiction', json.dumps(kws, ensure_ascii=False)))
                msg = f'Theme “{g("label")}” saved'
            elif action == 'delete' and tid:
                wids = [r[0] for r in c.execute('SELECT work_id FROM work_themes WHERE theme_id=?', (tid,))]
                c.execute('DELETE FROM work_themes WHERE theme_id=?', (tid,))
                c.execute('DELETE FROM themes WHERE id=?', (tid,))
                for wid in wids:
                    db.refresh_work_derived(c, wid)
                msg = f'Theme deleted and removed from {len(wids)} works'
            elif action == 'merge' and tid and g('into') and g('into') != tid:
                wids = [r[0] for r in c.execute('SELECT work_id FROM work_themes WHERE theme_id=?', (tid,))]
                for wid in wids:
                    c.execute("INSERT OR IGNORE INTO work_themes(work_id,theme_id,score,source) VALUES (?,?,5,'merge')", (wid, g('into')))
                c.execute('DELETE FROM work_themes WHERE theme_id=?', (tid,))
                old = c.execute('SELECT keywords FROM themes WHERE id=?', (tid,)).fetchone()
                into = c.execute('SELECT keywords FROM themes WHERE id=?', (g('into'),)).fetchone()
                if old and into:
                    c.execute('UPDATE themes SET keywords=? WHERE id=?', (json.dumps(sorted(set(jl(into[0]) + jl(old[0]))), ensure_ascii=False), g('into')))
                c.execute('DELETE FROM themes WHERE id=?', (tid,))
                for wid in wids:
                    db.refresh_work_derived(c, wid)
                msg = f'Merged into {g("into")} ({len(wids)} works)'
            else:
                msg = 'Nothing done'
        audit(request, f'theme-{action}', f'theme:{tid}', {k: f.get(k) for k in f.keys() if k != 'csrf'})
        bust_nav()
        return back('/settings/themes', msg)

    @app.post('/settings/tags')
    async def s_tags_post(request: Request):
        need_admin(request)
        f = await request.form()
        g = lambda k: (f.get(k) or '').strip()
        action, tag_id = g('action'), search.to_int(g('id'))
        with db.tx() as c:
            if action == 'add' and g('name'):
                c.execute('INSERT OR IGNORE INTO tags(name) VALUES (?)', (g('name')[:80],)); msg = 'Tag added'
            elif action == 'rename' and tag_id and g('name'):
                other = c.execute('SELECT id FROM tags WHERE name=? AND id<>?', (g('name'), tag_id)).fetchone()
                if other:   # renaming onto an existing name merges
                    c.execute('INSERT OR IGNORE INTO work_tags(work_id,tag_id) SELECT work_id, ? FROM work_tags WHERE tag_id=?', (other[0], tag_id))
                    c.execute('DELETE FROM work_tags WHERE tag_id=?', (tag_id,)); c.execute('DELETE FROM tags WHERE id=?', (tag_id,))
                    msg = 'Tag merged into the existing one'
                else:
                    c.execute('UPDATE tags SET name=? WHERE id=?', (g('name')[:80], tag_id)); msg = 'Tag renamed'
            elif action == 'delete' and tag_id:
                c.execute('DELETE FROM work_tags WHERE tag_id=?', (tag_id,)); c.execute('DELETE FROM tags WHERE id=?', (tag_id,)); msg = 'Tag deleted'
            elif action == 'delete_unused':
                n = c.execute('DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM work_tags)').rowcount; msg = f'{n} unused tags deleted'
            else:
                msg = 'Nothing done'
        audit(request, f'tag-{action}', f'tag:{tag_id or g("name")}', g('name'))
        bust_nav()
        return back('/settings/tags', msg)

    # ------------------------------------------------------------ users
    @app.get('/settings/users', response_class=HTMLResponse)
    def s_users(request: Request):
        con = db.get()
        users = con.execute('''SELECT u.*, (SELECT count(*) FROM sessions s WHERE s.user_id=u.id AND s.expires_at>?) sessions
                               FROM users u ORDER BY u.username COLLATE NOCASE''', (auth.now(),)).fetchall()
        fails = con.execute("SELECT username, ip, at FROM login_attempts WHERE ok=0 ORDER BY id DESC LIMIT 30").fetchall()
        return page(request, 'users', users=users, fails=fails)

    @app.post('/settings/users')
    async def s_users_post(request: Request):
        need_admin(request)
        f = await request.form()
        g = lambda k: (f.get(k) or '').strip()
        action, uid = g('action'), search.to_int(g('id'))
        me = request.state.user
        try:
            if action == 'add':
                auth.create_user(g('username'), f.get('password') or '', g('role') or 'reader'); msg = f'User {g("username")} created'
            elif action == 'password' and uid:
                auth.set_password(uid, f.get('password') or ''); auth.end_sessions(uid); msg = 'Password set; that user was signed out'
            elif action == 'role' and uid:
                if uid == me['id'] and g('role') != 'admin':
                    raise ValueError('You cannot remove your own admin role')
                with db.tx() as c:
                    c.execute('UPDATE users SET role=? WHERE id=?', (g('role') if g('role') in ('admin', 'reader') else 'reader', uid))
                msg = 'Role changed'
            elif action in ('disable', 'enable') and uid:
                if uid == me['id']:
                    raise ValueError('You cannot disable yourself')
                with db.tx() as c:
                    c.execute('UPDATE users SET disabled=? WHERE id=?', (1 if action == 'disable' else 0, uid))
                if action == 'disable':
                    auth.end_sessions(uid)
                msg = f'User {action}d'
            elif action == 'signout' and uid:
                auth.end_sessions(uid, keep_token=request.cookies.get(auth.COOKIE) if uid == me['id'] else None); msg = 'Sessions ended'
            elif action == 'delete' and uid:
                if uid == me['id']:
                    raise ValueError('You cannot delete yourself')
                with db.tx() as c:
                    c.execute('DELETE FROM sessions WHERE user_id=?', (uid,)); c.execute('DELETE FROM users WHERE id=?', (uid,))
                msg = 'User deleted'
            else:
                msg = 'Nothing done'
        except (ValueError, sqlite3.IntegrityError) as e:
            msg = f'Failed: {e}'
        audit(request, f'user-{action}', f'user:{uid or g("username")}', g('role'))
        return back('/settings/users', msg)

    # ------------------------------------------------------------ diagnostics
    @app.get('/settings/diagnostics', response_class=HTMLResponse)
    def s_diag(request: Request):
        con = db.get()
        root = config.LIBRARY_ROOT
        checks = []

        def add(name, ok, detail):
            checks.append(dict(name=name, ok=ok, detail=detail))

        add('Library folder mounted', root.exists() and root.is_dir(), str(root))
        if root.exists():
            ok, m = files.check_rw(root); add('Library root: read/write/rename/delete', ok, m)
            areas = sorted(d for d in root.iterdir() if d.is_dir() and re.match(r'\d\d ', d.name))
            if areas:
                ok, m = files.check_rw(areas[0]); add(f'Area folder ({areas[0].name}): read/write/delete', ok, m)
            b = files.bin_dir()
            try:
                b.mkdir(exist_ok=True)
            except OSError:
                pass
            ok, m = files.check_rw(b); add(f'BIN ({config.BIN_NAME}): read/write/delete', ok, m)
            sample = con.execute("SELECT path FROM files WHERE missing=0 ORDER BY random() LIMIT 50").fetchall()
            readable = sum(1 for r in sample if files.exists(r[0]) and os.access(files.abs_path(r[0]), os.R_OK))
            add('Sample of 50 catalogued files readable', readable == len(sample), f'{readable}/{len(sample)}')
        for name, path in (('Data folder', config.DATA_DIR), ('Covers cache', config.COVERS_DIR), ('CSV snapshot folder', config.CSV_DIR)):
            ok, m = files.check_rw(path); add(f'{name}: read/write/delete', ok, f'{path} · {m}')
        for tool in ('pdftoppm', 'pdftotext', 'pdfinfo', 'bsdtar'):
            add(f'Tool: {tool}', bool(shutil.which(tool)), shutil.which(tool) or 'not installed')
        try:
            ic = con.execute('PRAGMA quick_check').fetchone()[0]
        except sqlite3.Error as e:
            ic = str(e)
        add('Database quick check', ic == 'ok', ic)
        nw, nf = con.execute('SELECT count(*) FROM works').fetchone()[0], con.execute('SELECT count(*) FROM works_fts').fetchone()[0]
        add('Search index complete', nw == nf, f'{nf} of {nw} records indexed')
        miss = con.execute('SELECT count(*) FROM files WHERE missing=1').fetchone()[0]
        add('No missing files (last scan)', miss == 0, f'{miss} missing')
        admins = con.execute("SELECT count(*) FROM users WHERE role='admin' AND disabled=0").fetchone()[0]
        add('At least one active admin', admins > 0, f'{admins}')
        add('Secure cookies', config.COOKIE_SECURE, 'on' if config.COOKIE_SECURE else 'off (COOKIE_SECURE=0, only for local http testing)')
        du = shutil.disk_usage(root if root.exists() else config.DATA_DIR)
        info = dict(version=ctx(request)['version'], python=sys.version.split()[0], sqlite=sqlite3.sqlite_version, platform=platform.platform(),
                    db_size=os.path.getsize(config.DB_PATH) if config.DB_PATH.exists() else 0,
                    covers=len(list(config.COVERS_DIR.glob('*.webp'))), disk_free=du.free, disk_total=du.total,
                    uid=os.getuid() if hasattr(os, 'getuid') else '', gid=os.getgid() if hasattr(os, 'getgid') else '')
        level = request.query_params.get('level', 'WARNING')
        levels = {'ERROR': ('ERROR', 'CRITICAL'), 'WARNING': ('WARNING', 'ERROR', 'CRITICAL'), 'ALL': ('INFO', 'WARNING', 'ERROR', 'CRITICAL')}[level if level in ('ERROR', 'WARNING', 'ALL') else 'WARNING']
        logs = con.execute(f"SELECT * FROM app_log WHERE level IN ({','.join('?' * len(levels))}) ORDER BY id DESC LIMIT 200", levels).fetchall()
        return page(request, 'diagnostics', checks=checks, info=info, logs=logs, level=level)

    @app.post('/settings/diagnostics/clear')
    def s_diag_clear(request: Request):
        need_admin(request)
        with db.tx() as c:
            c.execute('DELETE FROM app_log')
        audit(request, 'clear-log', 'app_log', '')
        return back('/settings/diagnostics', 'Log cleared')

    # ------------------------------------------------------------ activity
    @app.get('/settings/activity', response_class=HTMLResponse)
    def s_activity(request: Request):
        rows = db.get().execute('SELECT * FROM audit ORDER BY id DESC LIMIT 300').fetchall()
        return page(request, 'activity', rows=rows)
