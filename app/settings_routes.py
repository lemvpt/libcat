"""Settings section (administrators): catalog, themes & tags, users, diagnostics, activity."""
import json, os, platform, re, shutil, sqlite3, subprocess, sys
from urllib.parse import quote
from fastapi import HTTPException, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from . import auth, config, db, files, importer, jobs, reminder, search, tools
from .db import jl


TAG_SORTS = {'name': ('Alphabetical', ''), 'most': ('Most records first', 'n DESC,'), 'fewest': ('Fewest records first', 'n,')}


def back(url, msg, err=False):
    """Back to a page with a message for its balloon; err (or a partial failure in the text) makes the balloon red."""
    err = err or msg.startswith('Failed') or 'not renamed' in msg
    return RedirectResponse(f"{url}{'&' if '?' in url else '?'}msg={quote(msg)}{'&err=1' if err else ''}", 303)


def counts():
    """What waits for an administrator."""
    con = db.get()
    return dict(
        review=con.execute("SELECT count(*) FROM works WHERE needs_review=1 AND visibility<>'pending'").fetchone()[0],
        imports=con.execute('SELECT count(*) FROM imports').fetchone()[0],
        unlinked=con.execute('SELECT count(*) FROM files WHERE id NOT IN (SELECT file_id FROM work_files)').fetchone()[0],
        missing=con.execute('SELECT count(*) FROM files WHERE missing=1').fetchone()[0],
        authors=len(tools.author_groups(con)),
        shares=con.execute('SELECT count(*) FROM shares WHERE revoked=0 AND expires_at>?', (auth.now(),)).fetchone()[0],
        errors=con.execute("SELECT count(*) FROM app_log WHERE level IN ('ERROR','CRITICAL') AND at > datetime('now','-7 days')").fetchone()[0])


def overview():
    """The totals on the settings overview."""
    con = db.get()
    return dict(
        works=con.execute("SELECT count(*) FROM works WHERE visibility<>'pending'").fetchone()[0],
        hidden=con.execute("SELECT count(*) FROM works WHERE visibility='hidden'").fetchone()[0],
        files=con.execute('SELECT count(*) FROM files').fetchone()[0],
        users=con.execute('SELECT count(*) FROM users').fetchone()[0])


def register(app, tpl, ctx, need_admin, audit, bust_nav):

    def menu(c):
        """The settings navigation: (group label, [(section, label, href, count)])."""
        return [
            (None, [('index', 'Overview', '/settings', None)]),
            ('Catalog', [('catalog', 'Add records', '/settings/catalog', None),
                         ('imports', 'Imports', '/settings/imports', c['imports'] or None),
                         ('review', 'Review queue', '/settings/review', c['review']),
                         ('unlinked', 'Unlinked files', '/settings/unlinked', c['unlinked']),
                         ('missing', 'Missing files', '/settings/missing', c['missing']),
                         ('filetypes', 'File types', '/settings/filetypes', None),
                         ('export', 'Export', '/settings/export', None),
                         ('shares', 'Share links', '/settings/shares', c['shares'] or None),
                         ('maintenance', 'Maintenance', '/settings/maintenance', None),
                         ('bin', 'BIN', '/settings/bin', None)]),
            ('Classification', [('authors', 'Author names', '/settings/authors', c['authors']),
                                ('themes', 'Themes', '/settings/themes', None),
                                ('tags', 'Tags', '/settings/tags', None)]),
            ('Users', [('users', 'Accounts', '/settings/users', None),
                       ('users-new', 'Add a user', '/settings/users/new', None),
                       ('signins', 'Failed sign-ins', '/settings/users/signins', None)]),
            ('System', [('diagnostics', 'Diagnostics', '/settings/diagnostics', None),
                        ('log', 'Errors and messages', '/settings/log', c['errors']),
                        ('activity', 'Activity', '/settings/activity', None),
                        ('options', 'Options', '/settings/options', None)]),
        ]

    def page(request, name, section=None, **kw):
        need_admin(request)
        c = counts()
        return tpl.TemplateResponse(request, f'settings/{name}.html',
                                    ctx(request, section=section or name, menu=menu(c), scount=c,
                                        msg=request.query_params.get('msg'), jobs=jobs.STATE, **kw))

    # ------------------------------------------------------------ overview
    @app.get('/settings', response_class=HTMLResponse)
    def s_index(request: Request):
        return page(request, 'index', stats=overview())

    # ------------------------------------------------------------ catalog
    @app.get('/settings/catalog', response_class=HTMLResponse)
    def s_catalog(request: Request):
        return page(request, 'catalog', types=config.TYPES, max_mb=config.UPLOAD_MAX_MB, import_name=config.IMPORT_NAME,
                    ocr=bool(importer.ocr_langs()))

    @app.get('/settings/unlinked', response_class=HTMLResponse)
    def s_unlinked_page(request: Request):
        unlinked = db.get().execute('''SELECT * FROM files WHERE id NOT IN (SELECT file_id FROM work_files)
                                       ORDER BY date_added DESC LIMIT 300''').fetchall()
        return page(request, 'unlinked', unlinked=unlinked)

    @app.get('/settings/missing', response_class=HTMLResponse)
    def s_missing_page(request: Request):
        missing = db.get().execute('''SELECT f.*, wf.work_id, w.title FROM files f LEFT JOIN work_files wf ON wf.file_id=f.id
                                      LEFT JOIN works w ON w.id=wf.work_id WHERE f.missing=1 ORDER BY f.path LIMIT 300''').fetchall()
        return page(request, 'missing', missing=missing)

    @app.get('/settings/filetypes', response_class=HTMLResponse)
    def s_filetypes(request: Request):
        fts = db.get().execute('''SELECT f.filetype, count(*) n, sum(f.size) size, count(DISTINCT wf.work_id) works
                                   FROM files f LEFT JOIN work_files wf ON wf.file_id=f.id GROUP BY f.filetype ORDER BY n DESC''').fetchall()
        return page(request, 'filetypes', fts=fts)

    @app.get('/settings/export', response_class=HTMLResponse)
    def s_export(request: Request):
        return page(request, 'export')

    @app.get('/settings/maintenance', response_class=HTMLResponse)
    def s_maintenance(request: Request):
        return page(request, 'maintenance', numbered=jobs.numbered_folders(), last_scan=json.loads(db.setting('last_scan') or 'null'))

    @app.get('/settings/bin', response_class=HTMLResponse)
    def s_bin(request: Request):
        return page(request, 'binhome', section='bin', bin=jobs.bin_summary())

    @app.get('/settings/options', response_class=HTMLResponse)
    def s_options_page(request: Request):
        return page(request, 'options', sentence=db.setting('cite_sentence_case', '1'), rem=reminder.options(),
                    days=reminder.DAYS, smtp_ok=reminder.configured(), smtp_host=config.SMTP_HOST)

    @app.post('/settings/catalog/job')
    def s_job(request: Request, job: str = Form('')):
        need_admin(request)
        fns = {'scan': jobs.scan, 'covers': jobs.covers, 'themes': jobs.assign_themes, 'csv': jobs.write_csv,
               'reindex': lambda: (db.reindex_all(db.connect()), 'search index rebuilt')[1], 'ocr': jobs.ocr_scans,
               'folders': jobs.folder_numbers, 'sources': jobs.sources}
        if job == 'covers-retry':
            n = jobs.clear_failed_covers()
            job = 'covers'
        if job not in fns:
            return back('/settings/maintenance', 'Unknown job', err=True)
        started = jobs.start(job, fns[job])
        audit(request, 'job', job, '')
        bust_nav()
        return back('/settings/maintenance', f'{job}: started' if started else f'{job}: already running')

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
        return back('/settings/missing', f'{len(ids)} missing file entries removed from the catalog (records without files are marked for review)')

    @app.post('/settings/catalog/unlinked')
    async def s_unlinked(request: Request):
        """Unlinked files: make a record for each selected file, attach to a record, or move to the BIN."""
        need_admin(request)
        f = await request.form()
        ids = [search.to_int(x) for x in f.getlist('file') if search.to_int(x)]
        action = f.get('action')
        rename = bool(f.get('rename'))
        con = db.get()
        n = renamed = 0
        problems, failed = [], []
        if action == 'records':
            user = request.state.user['username']
            for fid in ids:
                fr = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
                if fr and not con.execute('SELECT 1 FROM work_files WHERE file_id=?', (fid,)).fetchone():
                    importer.intake(fr['path'], 'unlinked', user, details=None if rename else {'keep_place': True})
                    n += 1
            importer.kick()
            audit(request, 'records-from-files', 'files', f'{n} files sent to Imports')
            bust_nav()
            return back('/settings/imports', f'{n} files are being analysed; their records wait here for approval')
        if action == 'records-quick':
            for fid in ids:
                fr = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
                if not fr:
                    continue
                stem = os.path.splitext(fr['name'])[0]
                m = re.match(r'^(?P<a>[^-]+?) - (?P<y>\d{4}|n\.d\.) - (?P<t>.+)$', stem)
                title, authors, year = (m.group('t'), [m.group('a').strip()], search.to_int(m.group('y'))) if m else (stem, [], None)
                eds = 0
                if m and ' et al.' not in authors[0]:     # 'Doe & Roe' -> two authors, '(Ed.)' -> editors
                    ed = re.search(r'\s*\((Eds?)\.\)$', authors[0]); eds = 1 if ed else 0
                    authors = [a.strip() for a in re.split(r' & ', authors[0][:ed.start()] if ed else authors[0]) if a.strip()]
                with db.tx() as c:
                    wid = c.execute('''INSERT INTO works(citekey,type,title,authors,editors_only,year,form,visibility,needs_review,date_added,updated_at,notes)
                        VALUES (?,?,?,?,?,?,?,?,1,?,?,?)''', (f'new{fid}', 'other', title, json.dumps(authors, ensure_ascii=False), eds, year,
                        'non-fiction', 'public', fr['date_added'] or auth.now(), auth.now(), 'created from an unlinked file')).lastrowid
                    c.execute("INSERT INTO work_files(work_id,file_id,role) VALUES (?,?,'primary')", (wid, fid))
                    files.fill_source(c, wid)
                    db.refresh_work_derived(c, wid); db.reindex(c, wid)
                n += 1
                if rename and not m:      # names already in the convention keep their (possibly fuller) author part
                    done, bad = tools.rename_to_standard(wid, {fid})
                    renamed += len(done); problems += bad
                    for x, y in done:
                        audit(request, 'rename-file', f'work:{wid}', {'from': x, 'to': y})
            audit(request, 'records-from-files', 'files', f'{n} records')
            msg = f'{n} records created and marked for review' + (f', {renamed} files renamed to the standard name' if rename else '')
        elif action == 'attach':
            wid = search.to_int(f.get('work_id'))
            if not wid or not con.execute('SELECT 1 FROM works WHERE id=?', (wid,)).fetchone():
                return back('/settings/unlinked', 'Give the id of an existing record (the number in its address /w/…)', err=True)
            with db.tx() as c:
                for fid in ids:
                    c.execute("INSERT OR IGNORE INTO work_files(work_id,file_id,role) VALUES (?,?,'alternative')", (wid, fid)); n += 1
                files.fill_source(c, wid)
                db.refresh_work_derived(c, wid); db.reindex(c, wid)
            audit(request, 'attach-files', f'work:{wid}', f'{n} files')
            msg = f'{n} files attached to record {wid}'
            if rename:
                done, problems = tools.rename_to_standard(wid, set(ids))
                renamed = len(done)
                for x, y in done:
                    audit(request, 'rename-file', f'work:{wid}', {'from': x, 'to': y})
                msg += f', {renamed} renamed to the standard name'
        elif action == 'bin':
            for fid in ids:
                fr = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
                if not fr:
                    continue
                try:
                    dst = files.move_to_bin(fr['path'], 'unlinked files')
                except OSError:
                    failed.append(fr['path'])
                    continue
                with db.tx() as c:
                    c.execute('''INSERT INTO removed_files(path,name,sha256,size,date_added,reason,moved_to,removed_at)
                                 VALUES (?,?,?,?,?,?,?,?)''', (fr['path'], fr['name'], fr['sha256'], fr['size'], fr['date_added'], 'unlinked', str(dst), auth.now()))
                    c.execute('DELETE FROM files WHERE id=?', (fid,)); c.execute('DELETE FROM file_text WHERE file_id=?', (fid,))
                n += 1
            audit(request, 'bin-unlinked', 'files', f'{n} files')
            msg = f'{n} files moved to the BIN'
            if failed:
                msg += f' · {len(failed)} could not be moved (not on disk? Scan the library, then see Missing files): ' + '; '.join(failed[:5])
        else:
            msg = 'Nothing selected'
        if problems:
            msg += ' · not renamed: ' + '; '.join(problems[:5])
        bust_nav()
        return back('/settings/unlinked', msg, err=bool(failed))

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
            return back('/settings/review' if f.get('from') == 'review' else '/all', 'Bulk delete cancelled: type DELETE to confirm', err=True)
        moved = jobs.delete_works(ids, with_files=bool(f.get('with_files')), user=request.state.user['username'])
        audit(request, 'bulk-delete', 'works', {'ids': ids[:500], 'count': len(ids), 'files_to_bin': moved})
        bust_nav()
        return back('/all', f'{len(ids)} records deleted, {moved} files moved to the BIN')

    @app.get('/settings/bin/{group}', response_class=HTMLResponse)
    def s_bin_group(request: Request, group: str):
        need_admin(request)
        if '/' in group or group.startswith('.'):
            return back('/settings/bin', 'Invalid folder', err=True)
        return page(request, 'bin', group=group, items=jobs.bin_list(group))

    @app.post('/settings/bin/empty')
    def s_bin_empty(request: Request, group: str = Form(''), confirm: str = Form('')):
        need_admin(request)
        if confirm.strip().upper() != 'EMPTY':
            return back('/settings/bin', 'Not emptied: type EMPTY to confirm', err=True)
        if group and ('/' in group or group.startswith('.')):
            return back('/settings/bin', 'Invalid folder', err=True)
        n = jobs.empty_bin(group or None)
        audit(request, 'empty-bin', group or 'all', f'{n} files permanently deleted')
        return back('/settings/bin', f'{n} files permanently deleted from the BIN')

    @app.post('/settings/catalog/options')
    def s_options(request: Request, site_title: str = Form(''), cite_sentence_case: str = Form('0')):
        need_admin(request)
        if site_title.strip():
            db.set_setting('site_title', site_title.strip()[:60])
        db.set_setting('cite_sentence_case', '1' if cite_sentence_case == '1' else '0')
        audit(request, 'options', 'settings', {'site_title': site_title, 'cite_sentence_case': cite_sentence_case})
        return back('/settings/options', 'Options saved')

    @app.post('/settings/options/reminder')
    def s_reminder(request: Request, on: str = Form('0'), email: str = Form(''), day: str = Form('0'), time: str = Form(''),
                   action: str = Form('save')):
        need_admin(request)
        try:
            # the address the administrator is using now goes into the email as the link to Imports
            url = f"{'https' if config.COOKIE_SECURE else 'http'}://{request.headers.get('host', '')}"
            reminder.save(on == '1', email, day, time, url)
        except ValueError as e:
            return RedirectResponse(f'/settings/options?err=1&msg={quote(f"Not saved: {e}")}#reminder', 303)
        audit(request, 'options', 'reminder', {'on': on, 'day': day, 'time': time})
        msg, err = 'Reminder saved', ''
        if action == 'test':
            try:
                msg = f'Saved. Test email sent to {reminder.send_test()}'
            except Exception as e:
                msg, err = f'Saved, but the test email was not sent: {e}', '&err=1'
        elif on == '1' and not reminder.configured():
            msg = 'Reminder saved. It cannot be sent until the mail server is set in .env'
        return RedirectResponse(f'/settings/options?msg={quote(msg)}{err}', 303)

    # ------------------------------------------------------------ share links
    @app.get('/settings/shares', response_class=HTMLResponse)
    def s_shares(request: Request):
        rows = db.get().execute('''SELECT s.*, w.title, f.path FROM shares s LEFT JOIN works w ON w.id=s.work_id
                                   LEFT JOIN files f ON f.id=s.file_id ORDER BY s.id DESC LIMIT 200''').fetchall()
        return page(request, 'shares', shares=rows, now=auth.now(), days=db.setting('share_days', '30'))

    @app.post('/settings/shares')
    async def s_shares_post(request: Request):
        need_admin(request)
        f = await request.form()
        action, sid = f.get('action', ''), search.to_int(f.get('id'))
        with db.tx() as c:
            if action == 'revoke' and sid:
                c.execute('UPDATE shares SET revoked=1 WHERE id=?', (sid,)); msg = 'Link revoked'
            elif action == 'revoke_all':
                n = c.execute('UPDATE shares SET revoked=1 WHERE revoked=0 AND expires_at>?', (auth.now(),)).rowcount; msg = f'{n} links revoked'
            elif action == 'clear':
                n = c.execute('DELETE FROM shares WHERE revoked=1 OR expires_at<=?', (auth.now(),)).rowcount; msg = f'{n} old links removed from the list'
            elif action == 'days':
                d = max(1, min(365, search.to_int(f.get('days')) or 30))
                c.execute("INSERT INTO settings(key,value) VALUES ('share_days',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(d),))
                msg = f'New links last {d} days'
            else:
                msg = 'Nothing done'
        audit(request, f'share-{action}', f'share:{sid or ""}', msg)
        return back('/settings/shares', msg)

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
        sort = request.query_params.get('sort')
        sort = sort if sort in TAG_SORTS else 'name'
        tags = db.get().execute(f'''SELECT t.*, (SELECT count(*) FROM work_tags wt WHERE wt.tag_id=t.id) n FROM tags t
                                 ORDER BY {TAG_SORTS[sort][1]} t.name COLLATE NOCASE''').fetchall()
        return page(request, 'tags', tags=tags, sort=sort, sorts=[(k, v[0]) for k, v in TAG_SORTS.items()])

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
                        return back('/settings/themes', 'A theme needs a name', err=True)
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
        return back('/settings/tags' + (f"?sort={g('sort')}" if g('sort') in TAG_SORTS else ''), msg)

    # ------------------------------------------------------------ users
    @app.get('/settings/users', response_class=HTMLResponse)
    def s_users(request: Request):
        con = db.get()
        users = con.execute('''SELECT u.*, (SELECT count(*) FROM sessions s WHERE s.user_id=u.id AND s.expires_at>?) sessions
                               FROM users u ORDER BY u.username COLLATE NOCASE''', (auth.now(),)).fetchall()
        return page(request, 'users', users=users, roles=auth.ROLES, yearly=auth.yearly_status())

    @app.get('/settings/users/new', response_class=HTMLResponse)
    def s_users_new(request: Request):
        return page(request, 'users_new', section='users-new', roles=auth.ROLES)

    @app.get('/settings/users/signins', response_class=HTMLResponse)
    def s_signins(request: Request):
        fails = db.get().execute("SELECT username, ip, at FROM login_attempts WHERE ok=0 ORDER BY id DESC LIMIT 100").fetchall()
        return page(request, 'signins', fails=fails)

    @app.post('/settings/users')
    async def s_users_post(request: Request):
        need_admin(request)
        f = await request.form()
        g = lambda k: (f.get(k) or '').strip()
        action, uid = g('action'), search.to_int(g('id'))
        me = request.state.user
        try:
            target = db.get().execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone() if uid else None
            if auth.is_shared(target) and action not in ('signout',):
                raise ValueError('the yearly login is managed under Yearly subscription')
            if action == 'yearly_on':
                auth.yearly_set(True); msg = 'Yearly subscription on'
            elif action == 'yearly_off':
                auth.yearly_set(False); msg = 'Yearly subscription off; its sessions were ended'
            elif action == 'yearly_password':
                auth.yearly_new_password(); msg = 'New yearly password generated; its sessions were ended'
            elif action == 'add':
                auth.create_user(g('username'), f.get('password') or '', g('role') or 'reader'); msg = f'User {g("username")} created'
            elif action == 'password' and uid:
                auth.set_password(uid, f.get('password') or ''); auth.end_sessions(uid); msg = 'Password set; that user was signed out'
            elif action == 'role' and uid:
                if uid == me['id'] and g('role') != 'admin':
                    raise ValueError('You cannot remove your own admin role')
                if g('role') not in auth.ROLES:
                    raise ValueError('unknown role')
                with db.tx() as c:
                    c.execute('UPDATE users SET role=? WHERE id=?', (g('role'), uid))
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
        if action.startswith('yearly'):
            return RedirectResponse(f"/settings/users?msg={quote(msg)}{'&err=1' if msg.startswith('Failed') else ''}#yearly", 303)
        return back('/settings/users/new' if action == 'add' and msg.startswith('Failed') else '/settings/users', msg)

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
            areas = [d for d in (root / files.area_folder(c) for c in config.AREAS) if d.is_dir()]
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
        return page(request, 'diagnostics', checks=checks, info=info)

    @app.get('/settings/log', response_class=HTMLResponse)
    def s_log(request: Request):
        level = request.query_params.get('level', 'WARNING')
        levels = {'ERROR': ('ERROR', 'CRITICAL'), 'WARNING': ('WARNING', 'ERROR', 'CRITICAL'), 'ALL': ('INFO', 'WARNING', 'ERROR', 'CRITICAL')}[level if level in ('ERROR', 'WARNING', 'ALL') else 'WARNING']
        logs = db.get().execute(f"SELECT * FROM app_log WHERE level IN ({','.join('?' * len(levels))}) ORDER BY id DESC LIMIT 200", levels).fetchall()
        return page(request, 'log', logs=logs, level=level,
                    any_logs=bool(logs) or db.get().execute('SELECT 1 FROM app_log LIMIT 1').fetchone() is not None)

    @app.post('/settings/diagnostics/clear')
    def s_diag_clear(request: Request):
        need_admin(request)
        with db.tx() as c:
            c.execute('DELETE FROM app_log')
        audit(request, 'clear-log', 'app_log', '')
        return back('/settings/log', 'Log cleared')

    # ------------------------------------------------------------ review queue (batch)
    REVIEW_PER = 40

    @app.get('/settings/review', response_class=HTMLResponse)
    def s_review(request: Request):
        con = db.get()
        pg = max(1, search.to_int(request.query_params.get('page')) or 1)
        q = (request.query_params.get('q') or '').strip()
        where, args = "w.needs_review=1 AND w.visibility<>'pending'", []
        if q:
            # every field of the record and the path of its file, words in any order
            words = search.fold(q).replace(',', ' ').replace(';', ' ').split()
            paths = dict(con.execute("SELECT work_id, f.path FROM work_files JOIN files f ON f.id=file_id WHERE role='primary'"))
            ids = [w['id'] for w, t in search.record_texts(con, True, 'w.needs_review=1')
                   if all(x in t or x in search.fold(paths.get(w['id'], '')) for x in words)]
            where += ' AND w.id IN (SELECT value FROM json_each(?))'; args.append(json.dumps(ids))
        total = con.execute(f"""SELECT count(*) FROM works w LEFT JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary'
            LEFT JOIN files f ON f.id=wf.file_id WHERE {where}""", args).fetchone()[0]
        rows = con.execute(f"""SELECT w.*, f.id fid, f.path fpath, f.filetype ftype FROM works w
            LEFT JOIN work_files wf ON wf.work_id=w.id AND wf.role='primary' LEFT JOIN files f ON f.id=wf.file_id
            WHERE {where} ORDER BY w.date_added DESC, w.id DESC LIMIT {REVIEW_PER} OFFSET {(pg - 1) * REVIEW_PER}""", args).fetchall()
        themes = con.execute('SELECT id, label, form FROM themes ORDER BY form DESC, label').fetchall()
        return page(request, 'review', rows=rows, total=total, pg=pg, pages=(total + REVIEW_PER - 1) // REVIEW_PER, q=q,
                    types=config.TYPES, all_themes=themes)

    @app.post('/settings/review')
    async def s_review_post(request: Request):
        need_admin(request)
        f = await request.form()
        g = lambda k: (f.get(k) or '').strip()
        ids = [search.to_int(x) for x in f.getlist('w') if search.to_int(x)]
        action = g('action')
        back_url = '/settings/review' + (f"?q={quote(g('q'))}" if g('q') else '')
        if not ids:
            return back(back_url, 'Nothing selected: tick the records first', err=True)
        con = db.get()
        renamed, problems, n = 0, [], 0
        if action == 'delete':
            moved = jobs.delete_works(ids, with_files=bool(f.get('with_files')), user=request.state.user['username'])
            audit(request, 'bulk-delete', 'works', {'ids': ids, 'count': len(ids), 'files_to_bin': moved, 'from': 'review'})
            bust_nav()
            return back(back_url, f'{len(ids)} records deleted' + (f', {moved} files moved to the BIN' if moved else ''))
        for wid in ids:
            w = con.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone()
            if not w:
                continue
            before = dict(w)
            sets = {}
            if action == 'save':
                if f'title_{wid}' in f:
                    sets['title'] = g(f'title_{wid}') or w['title']
                    authors = [a.strip() for a in re.split(r'\s*;\s*|\n', g(f'authors_{wid}')) if a.strip()]
                    sets['authors'] = json.dumps(authors, ensure_ascii=False)
                    sets['year'] = search.to_int(g(f'year_{wid}'))
                    if g(f'type_{wid}') in config.TYPES:
                        sets['type'] = g(f'type_{wid}')
                    if g(f'form_{wid}') in config.FORMS:
                        sets['form'] = g(f'form_{wid}')
                sets['needs_review'] = 0
            elif action == 'ok':
                sets['needs_review'] = 0
            elif action == 'apply':
                if g('set_type') in config.TYPES:
                    sets['type'] = g('set_type')
                if g('set_form') in config.FORMS:
                    sets['form'] = g('set_form')
                if g('set_vis') in ('public', 'hidden'):
                    sets['visibility'] = g('set_vis')
            with db.tx() as c:
                if sets:
                    sets['updated_at'] = auth.now()
                    c.execute(f"UPDATE works SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), wid))
                if action == 'apply' and g('add_theme'):
                    c.execute("INSERT OR IGNORE INTO work_themes(work_id,theme_id,score,source) VALUES (?,?,9,'manual')", (wid, g('add_theme')))
                if action == 'apply' and g('add_tag'):
                    c.execute('INSERT OR IGNORE INTO tags(name) VALUES (?)', (g('add_tag')[:80],))
                    tid = c.execute('SELECT id FROM tags WHERE name=?', (g('add_tag')[:80],)).fetchone()[0]
                    c.execute('INSERT OR IGNORE INTO work_tags(work_id,tag_id) VALUES (?,?)', (wid, tid))
                db.refresh_work_derived(c, wid); db.reindex(c, wid)
            after = dict(con.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone())
            changed = {k: [before.get(k), after.get(k)] for k in after if before.get(k) != after.get(k) and k not in ('updated_at',)}
            audit(request, 'review-' + action, f'work:{wid}', changed)
            n += 1
            if action in ('save', 'ok') and f.get('rename'):
                done, bad = tools.rename_to_standard(wid)
                renamed += len(done); problems += bad
                for x, y in done:
                    audit(request, 'rename-file', f'work:{wid}', {'from': x, 'to': y})
        tools.forget_cache(); bust_nav()
        msg = {'save': f'{n} records saved and marked as reviewed', 'ok': f'{n} records marked as reviewed',
               'apply': f'Changes applied to {n} records'}.get(action, 'Nothing done')
        if renamed:
            msg += f', {renamed} files renamed'
        if problems:
            msg += ' · not renamed: ' + '; '.join(problems[:5])
        return back(back_url, msg)

    # ------------------------------------------------------------ author name variants
    @app.get('/settings/authors', response_class=HTMLResponse)
    def s_authors(request: Request):
        groups = tools.author_groups(db.get(), use_cache=False)
        q = tools.fold(request.query_params.get('q') or '')
        shown = [g for g in groups if not q or any(q in tools.fold(n) for n, _ in g['names'])]
        ignored = len(jl(db.setting('author_ignore', '[]')))
        return page(request, 'authors', groups=shown[:150], total=len(groups), nshown=len(shown), ignored=ignored,
                    q=request.query_params.get('q') or '')

    @app.post('/settings/authors')
    async def s_authors_post(request: Request):
        need_admin(request)
        f = await request.form()
        action = f.get('action')
        variants = [v for v in f.getlist('variant') if v.strip()]
        if action == 'unignore':
            db.set_setting('author_ignore', '[]'); tools.forget_cache()
            return back('/settings/authors', 'Dismissed suggestions are shown again')
        if len(variants) < 2:
            return back('/settings/authors', 'Nothing to merge')
        if action == 'ignore':
            ig = jl(db.setting('author_ignore', '[]'))
            ig.append(tools.group_key(variants))
            db.set_setting('author_ignore', json.dumps(sorted(set(ig)), ensure_ascii=False)); tools.forget_cache()
            audit(request, 'authors-ignore', 'authors', variants)
            return back('/settings/authors', 'Suggestion dismissed: these names stay separate')
        canonical = (f.get('custom') or '').strip() or (f.get('canonical') or '').strip()
        if not canonical:
            return back('/settings/authors', 'Choose the spelling to keep', err=True)
        wids = tools.merge_authors(variants, canonical)
        audit(request, 'authors-merge', 'authors', {'variants': variants, 'into': canonical, 'works': wids[:200]})
        renamed = 0
        if f.get('rename'):
            for wid in wids:
                done, _ = tools.rename_to_standard(wid)
                renamed += len(done)
                for x, y in done:
                    audit(request, 'rename-file', f'work:{wid}', {'from': x, 'to': y})
        bust_nav()
        return back('/settings/authors', f'{len(variants)} spellings merged into “{canonical}” in {len(wids)} records'
                    + (f', {renamed} files renamed' if renamed else ''))

    # ------------------------------------------------------------ activity
    @app.get('/settings/activity', response_class=HTMLResponse)
    def s_activity(request: Request):
        rows = db.get().execute('SELECT * FROM audit ORDER BY id DESC LIMIT 300').fetchall()
        return page(request, 'activity', rows=rows)

    register_imports(app, tpl, ctx, need_admin, audit, bust_nav, page)


def register_imports(app, tpl, ctx, need_admin, audit, bust_nav, page_fn):
    """Uploads (in pieces, so large files pass proxies with a request size limit) and the Imports review page."""
    import secrets, unicodedata
    page = page_fn

    def need_uploader(request, meta=None):
        """Administrators and contributors; an upload that has begun belongs to whoever began it."""
        u = request.state.user
        if not u or u['role'] not in ('admin', 'contributor'):
            raise HTTPException(403, 'Administrators and contributors only')
        if meta and meta['by'] != u['username']:
            raise HTTPException(403, 'Not your upload')
        return u

    def staged(request, uid):
        need_uploader(request)
        try:
            d = staging(uid)
            meta = json.loads((d / 'upload.json').read_text())
        except (ValueError, OSError):
            raise HTTPException(404, 'No such upload')
        need_uploader(request, meta)
        return d, meta

    def staging(uid):
        if not re.fullmatch(r'[a-f0-9]{24}', uid or ''):
            raise ValueError('bad upload id')
        return config.STAGING_DIR / uid

    @app.post('/upload/start')
    async def up_start(request: Request):
        user = need_uploader(request)
        d = await request.json()
        name = unicodedata.normalize('NFC', os.path.basename(str(d.get('name') or '')).strip())
        name = re.sub(r'[\x00-\x1f/\\:*?"<>|]', '', name)[:180].strip(' .')
        size = int(d.get('size') or 0)
        ext = os.path.splitext(name)[1].lstrip('.').lower()
        if not name or ext not in importer.ALLOWED:
            return JSONResponse({'error': f'{ext or "this"} files are not accepted'}, 400)
        if size <= 0 or size > config.UPLOAD_MAX_MB * 1024 * 1024:
            return JSONResponse({'error': f'files up to {config.UPLOAD_MAX_MB} MB'}, 400)
        disks = [config.STAGING_DIR] + ([config.LIBRARY_ROOT] if user['role'] == 'contributor' else [])
        if any(shutil.disk_usage(x).free < size + 512 * 1024 * 1024 for x in disks):
            return JSONResponse({'error': 'not enough free disk space on the server'}, 507)
        uid = secrets.token_hex(12)
        d = staging(uid); d.mkdir(parents=True)
        (d / 'upload.json').write_text(json.dumps({'name': name, 'size': size, 'by': request.state.user['username']}))
        (d / 'part').touch()
        return JSONResponse({'id': uid, 'chunk': 16 * 1024 * 1024})   # small enough for slow uplinks behind a proxy timeout

    @app.post('/upload/{uid}/chunk')
    async def up_chunk(request: Request, uid: str, offset: int = 0):
        d, meta = staged(request, uid)
        part = d / 'part'
        if part.stat().st_size != offset:
            return JSONResponse({'error': 'out of order', 'have': part.stat().st_size}, 409)
        n = 0
        with open(part, 'ab') as fh:
            async for block in request.stream():
                n += len(block)
                if offset + n > meta['size'] or n > 64 * 1024 * 1024:
                    fh.truncate(offset)
                    return JSONResponse({'error': 'too much data'}, 400)
                fh.write(block)
        return JSONResponse({'have': offset + n})

    @app.post('/upload/{uid}/finish')
    def up_finish(request: Request, uid: str):
        d, meta = staged(request, uid)
        if (d / 'part').stat().st_size != meta['size']:
            return JSONResponse({'error': 'the upload is incomplete'}, 400)
        user = request.state.user
        if user['role'] == 'contributor':
            wid, stored = importer.contribute(d / 'part', meta['name'], user['username'])
            shutil.rmtree(d, ignore_errors=True)
            audit(request, 'contribute', f'work:{wid}', stored)
            bust_nav()
            return JSONResponse({'submitted': True})
        os.rename(d / 'part', d / meta['name'])
        (d / 'upload.json').unlink()
        wid = importer.intake(f"{files.STAGE}{uid}/{meta['name']}", 'upload', request.state.user['username'], meta['name'])
        importer.kick()
        audit(request, 'upload', f'work:{wid}', meta['name'])
        return JSONResponse({'work': wid})

    @app.post('/upload/{uid}/cancel')
    async def up_cancel(request: Request, uid: str):
        d, _ = staged(request, uid)
        shutil.rmtree(d, ignore_errors=True)
        return JSONResponse({'ok': True})

    def import_rows():
        rows = db.get().execute('''SELECT i.*, w.title, w.subtitle, w.authors, w.year, w.type, w.area, w.vis_after, w.series_index, w.cover,
            w.form, w.publisher, w.container, w.volume, w.language,
            s.name series_name, f.filetype, f.size, f.id fid, f.path,
            (SELECT group_concat(t.label, ', ') FROM work_themes wt JOIN themes t ON t.id=wt.theme_id WHERE wt.work_id=w.id) themes
            FROM imports i LEFT JOIN works w ON w.id=i.work_id LEFT JOIN files f ON f.id=i.file_id
            LEFT JOIN series s ON s.id=w.series_id ORDER BY i.id''').fetchall()
        out = []
        for r in rows:
            r = dict(r)
            r['authors'] = jl(r['authors'])
            r['warnings'] = json.loads(r['warnings'] or '[]')
            r['problems'] = [w[1:] for w in r['warnings'] if w.startswith('!')]
            # what has been filled in since the analysis is no longer mentioned
            settled = [t for t, have in (('no theme matched', r['themes']), ('no subject area', r['area']), ('no author found', r['authors']),
                                         ('no year found', r['year'])) if have]
            r['notes'] = [w for w in r['warnings'] if not w.startswith(('!', *settled))]
            r['details'] = json.loads(r['details'] or '{}')
            r['safe'] = r['state'] == 'ready' and not r['problems'] and (r['confidence'] or 0) >= 0.5
            out.append(r)
        return out

    @app.get('/settings/imports', response_class=HTMLResponse)
    def s_imports(request: Request):
        rows, con = import_rows(), db.get()
        for r in rows:      # what the bulk edit form shows as the present value of the selected records
            r['now'] = {k: ('; '.join(r[k]) if k == 'authors' else areas_label(r[k]) if k == 'area' else r[k]) or '' for k in
                        ('authors', 'year', 'type', 'form', 'area', 'publisher', 'container', 'volume', 'language', 'series_name', 'vis_after')}
        sel = {search.to_int(x) for x in (request.query_params.get('sel') or '').split(',')}
        return page(request, 'imports', rows=rows, sel=sel, types=config.TYPES,
                    all_series=con.execute('SELECT id, name FROM series ORDER BY name COLLATE NOCASE').fetchall(),
                    all_themes=con.execute('SELECT id, label, form FROM themes ORDER BY label COLLATE NOCASE').fetchall(), busy=sum(r['state'] not in ('ready', 'error', 'refused') for r in rows),
                    n_safe=sum(r['safe'] for r in rows), areas=config.AREAS, import_name=config.IMPORT_NAME)

    def areas_label(a):
        return config.AREAS.get(a, 'Unsorted')

    def edit_imports(request, ids, f):
        """The same change for several waiting imports. Returns (ids changed, error). An empty field is left alone; "-" empties it."""
        g = lambda k: (f.get(k) or '').strip()
        split = lambda k, sep: list(dict.fromkeys(x.strip() for x in re.split(sep, g(k)) if x.strip()))
        sets = {}
        for k in ('publisher', 'container', 'volume', 'language'):
            if g(k):
                sets[k] = '' if g(k) == '-' else g(k)
        if g('year'):
            y = search.to_int(g('year'))
            if g('year') != '-' and (y is None or not 0 <= y <= 2100):
                return [], 'The year must be a number up to 2100'
            sets['year'] = y
        if g('authors'):
            sets['authors'] = json.dumps([] if g('authors') == '-' else split('authors', r'[;\n]'), ensure_ascii=False)
            sets['editors_only'] = 1 if f.get('editors_only') and g('authors') != '-' else 0
        if g('type') in config.TYPES:
            sets['type'] = g('type')
        if g('form') in config.FORMS:
            sets['form'] = g('form')
        if g('area') == '-' or g('area') in config.AREAS:
            sets['area'] = None if g('area') == '-' else g('area')
        if g('vis') in ('public', 'hidden'):
            sets['vis_after'] = g('vis')
        con = db.get()
        known = {r[0] for r in con.execute('SELECT id FROM themes')}
        themes = [t for t in dict.fromkeys(f.getlist('theme')) if t in known]
        tags = [t[:80] for t in split('tags', r'[,;\n]') if t != '-']
        words = [k for k in split('keywords', r'[,;\n]') if k != '-']
        anew = {k: f.get(k + '_mode') == 'replace' for k in ('themes', 'tags', 'keywords')}
        no_tags, no_words = g('tags') == '-', g('keywords') == '-'
        series = search.to_int(g('series_id'))
        if series and not con.execute('SELECT 1 FROM series WHERE id=?', (series,)).fetchone():
            series = None
        if not (sets or themes or tags or words or no_tags or no_words or series or g('series_new') or g('series_id') == '-'):
            return [], 'Nothing to change: fill in at least one field'
        done, log = [], []
        with db.tx() as c:
            c.execute('BEGIN IMMEDIATE')        # nothing is approved or analysed again between the check and the change
            ids = [i for i in dict.fromkeys(ids) if c.execute("SELECT 1 FROM imports WHERE id=? AND state IN ('ready','error')", (i,)).fetchone()]
            if ids and g('series_new'):
                c.execute("INSERT OR IGNORE INTO series(name,kind,source) VALUES (?,'collection','manual')", (g('series_new'),))
                series = c.execute('SELECT id FROM series WHERE name=?', (g('series_new'),)).fetchone()[0]
            if series:
                sets['series_id'] = series
            elif g('series_id') == '-':
                sets['series_id'] = sets['series_index'] = None
            for i in ids:
                w = c.execute("SELECT w.* FROM works w JOIN imports i ON i.work_id=w.id WHERE i.id=? AND w.visibility='pending'", (i,)).fetchone()
                if not w:
                    continue
                wid, new = w['id'], {**sets, 'updated_at': auth.now()}
                if words or no_words:
                    new['keywords'] = json.dumps(words if anew['keywords'] or no_words else list(dict.fromkeys(jl(w['keywords']) + words)), ensure_ascii=False)
                c.execute(f"UPDATE works SET {', '.join(k + '=?' for k in new)} WHERE id=?", (*new.values(), wid))
                if themes:
                    if anew['themes']:
                        c.execute('DELETE FROM work_themes WHERE work_id=?', (wid,))
                    for t in themes:
                        c.execute("INSERT OR IGNORE INTO work_themes(work_id,theme_id,score,source) VALUES (?,?,9,'manual')", (wid, t))
                if no_tags or tags and anew['tags']:
                    c.execute('DELETE FROM work_tags WHERE work_id=?', (wid,))
                for t in tags:
                    c.execute('INSERT OR IGNORE INTO tags(name) VALUES (?)', (t,))
                    c.execute('INSERT OR IGNORE INTO work_tags(work_id,tag_id) SELECT ?, id FROM tags WHERE name=?', (wid, t))
                db.refresh_work_derived(c, wid); db.reindex(c, wid)
                after = c.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone()
                diff = {k: [w[k], after[k]] for k in after.keys() if w[k] != after[k] and k != 'updated_at'}
                if tags or no_tags:
                    diff['tags'] = tags or 'removed'
                log.append((wid, diff)); done.append(i)
        for wid, diff in log:
            audit(request, 'edit', f'work:{wid}', diff)
        return done, '' if done else 'Nothing changed (select rows that are ready)'

    @app.get('/settings/imports.json')
    def s_imports_json(request: Request):
        need_admin(request)
        rows = db.get().execute('SELECT state, count(*) n FROM imports GROUP BY state').fetchall()
        return JSONResponse({r['state']: r['n'] for r in rows})

    @app.post('/settings/imports')
    async def s_imports_post(request: Request):
        need_admin(request)
        f = await request.form()
        action = f.get('action') or ''
        user = request.state.user['username']
        con = db.get()
        ids = [search.to_int(x) for x in f.getlist('id') if search.to_int(x)]
        if action == 'folder':
            n, skipped = importer.scan_import_folder(user)
            audit(request, 'import-folder', config.IMPORT_NAME, f'{n} files')
            return back('/settings/imports', f'{n} files from {config.IMPORT_NAME} queued' +
                        (f'; skipped (type not accepted): {", ".join(skipped[:8])}' if skipped else '') if n or skipped
                        else f'No new files in the library folder {config.IMPORT_NAME}')
        if action == 'edit':
            done, err = edit_imports(request, ids, f)
            bust_nav()
            # the rows stay selected, ready to be approved
            keep = '/settings/imports' + ('?sel=' + ','.join(map(str, done or ids)) if 0 < len(done or ids) <= 500 else '')
            return back(keep, err or f"{len(done)} {'import' if len(done) == 1 else 'imports'} changed", err=bool(err))
        if action == 'approve_all':
            ids = [r['id'] for r in import_rows() if r['safe']]
            action = 'approve'
        if action in ('approve', 'reject', 'retry'):
            state = {'approve': 'approve', 'reject': 'reject', 'retry': 'queued'}[action]
            n = importer.queue(ids, state, user)
            bust_nav()
            verb = {'approve': 'approved: moving into the library', 'reject': 'rejected: moving to the BIN', 'retry': 'queued for analysis'}[action]
            return back(f.get('next') or '/settings/imports', f'{n} {verb}' if n else 'Nothing changed (select rows that are ready)')
        if action == 'attach':
            target = search.to_int(f.get('target'))
            if not target or not con.execute("SELECT 1 FROM works WHERE id=? AND visibility<>'pending'", (target,)).fetchone():
                return back('/settings/imports', 'Give the number of an existing record to add the file to', err=True)
            importer.queue(ids[:1], 'attach', user, {'attach_to': target})
            return back('/settings/imports', f'Adding the file to record {target} as another version')
        return back('/settings/imports', 'Nothing to do')
