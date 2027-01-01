"""Biblioteca web app: browse, search, read and manage the library catalog."""
import csv, io, json, unicodedata, logging, mimetypes, os, platform, re, secrets, shutil, sqlite3, subprocess, threading, time, traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, quote
from starlette.concurrency import run_in_threadpool

from fastapi import FastAPI, Request, Form, HTTPException, Depends
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse, Response, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import BaseHTTPMiddleware
from markupsafe import Markup, escape

from . import access, auth, cite, config, db, files, importer, palette, reading, reminder, search, jobs, tools
from .db import jl

VERSION = '1.0.0'
DASH_N = 6         # records in each list of the dashboard


def asset_v():
    """Cache-busting value for /static links: changes whenever a static file changes."""
    try:
        return format(int(max(e.stat().st_mtime for e in os.scandir(HERE / 'static') if e.is_file())), 'x')
    except (OSError, ValueError):
        return VERSION
HERE = Path(__file__).parent
class CSRFError(Exception):
    pass


async def csrf_check(request: Request):
    """Every POST (except sign-in) must carry the session's CSRF token. Runs as a dependency so the parsed
    form is shared with the route (reading it in middleware would leave the route an empty body)."""
    if request.method == 'POST' and not request.url.path.startswith('/login'):
        sess = getattr(request.state, 'sess', None)
        header = request.headers.get('x-csrf')
        if header is not None:          # uploads and JSON calls send the token in a header (their body is not a form)
            if not sess or not secrets.compare_digest(header, sess['csrf']):
                raise CSRFError()
            return
        form = await request.form()
        if not sess or form.get('csrf') != sess['csrf']:
            raise CSRFError()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(csrf_check)])


@app.exception_handler(CSRFError)
async def csrf_error(request: Request, exc: CSRFError):
    return Response('Invalid or expired form. Go back, reload the page and try again.', 403)
app.mount('/static', StaticFiles(directory=HERE / 'static'), name='static')
tpl = Jinja2Templates(directory=HERE / 'templates')


def linkify(text):
    """Escaped text with its http(s) addresses as links that open in a new tab."""
    out = []
    for i, part in enumerate(re.split(r'(https?://[^\s<>"]+)', str(text or ''))):
        if i % 2:
            url = part.rstrip('.,;:!?\'')
            while url.endswith(')') and url.count(')') > url.count('('):
                url = url[:-1].rstrip('.,;:!?\'')
            out.append(Markup('<a class="ext" href="{0}" target="_blank" rel="noopener noreferrer">{0}</a>').format(url) + part[len(url):])
        else:
            out.append(escape(part))
    return Markup('').join(out)


tpl.env.filters['linkify'] = linkify
tpl.env.globals.update(asset_v=asset_v, highlight=palette.highlight, highlight_css=palette.css)
log = logging.getLogger('ler')


# ---------------------------------------------------------------- logging to the database
class DBLogHandler(logging.Handler):
    def emit(self, record):
        try:
            con = db.connect()
            con.execute('INSERT INTO app_log(at,level,source,message) VALUES (?,?,?,?)',
                        (auth.now(), record.levelname, record.name, self.format(record)[:8000]))
            con.execute('DELETE FROM app_log WHERE id < (SELECT max(id) - 5000 FROM app_log)')
            con.commit(); con.close()
        except Exception:
            pass


@app.on_event('startup')
def startup():
    # Fewer request threads = fewer SQLite connections and malloc arenas held while idle (default is 40).
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = max(2, int(os.environ.get('THREADS', '6')))
    db.init()
    files.ensure_import_dir()
    h = DBLogHandler(); h.setLevel(logging.WARNING)
    logging.getLogger().addHandler(h)
    log.setLevel(logging.INFO)
    try:
        importer.resume()
    except Exception:
        log.exception('could not resume imports')
    reminder.start()
    if not db.get().execute("SELECT count(*) FROM users WHERE role='admin'").fetchone()[0]:
        log.warning('No admin account yet. Create one with: docker compose exec libcat python -m app.cli create-admin')


# ---------------------------------------------------------------- middleware: auth gate, headers, errors
PUBLIC = ('/login', '/static/', '/healthz', '/favicon.ico', '/s/')
CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline' blob:; script-src 'self'; "
       "font-src 'self' data: blob:; frame-src 'self' blob:; media-src 'self' blob:; connect-src 'self' blob:; "
       "object-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")

# PDF.js decodes scanned images (JBIG2, JPEG 2000) with WebAssembly; its reader page and its workers may run that.
CSP_PDF = CSP.replace("script-src 'self'", "script-src 'self' 'wasm-unsafe-eval'")


class Gate(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        user, sess = (None, None)
        if not path.startswith('/static/'):
            auth.yearly_tick()
            user, sess = auth.current(request)
        request.state.user, request.state.sess = user, sess
        if not user and not path.startswith(PUBLIC):
            if request.method == 'GET' and not path.startswith(('/f/', '/cover/', '/comic/')):
                return RedirectResponse('/login?next=' + quote(str(request.url.path) + ('?' + request.url.query if request.url.query else '')), 303)
            return Response('Login required', 401)
        if auth.is_shared(user) and not sess['welcomed'] and path not in ('/welcome', '/logout') and not path.startswith(PUBLIC):
            if request.method == 'GET' and not path.startswith(('/cover/', '/comic/')):
                return RedirectResponse('/welcome?next=' + quote(path + ('?' + request.url.query if request.url.query else '')), 303)
            return Response('Read the message first', 403)
        try:
            resp = await call_next(request)
        except Exception as e:
            log.error('%s %s\n%s', request.method, path, traceback.format_exc())
            return tpl.TemplateResponse(request, 'error.html', ctx(request, code=500, message='Something went wrong. The error was logged in Settings › Errors and messages.'), status_code=500)
        resp.headers.setdefault('Content-Security-Policy', CSP_PDF if path.startswith('/static/vendor/pdfjs/') else CSP)
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('Referrer-Policy', 'same-origin')
        resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        if not path.startswith('/static/'):
            resp.headers.setdefault('Cache-Control', 'private, no-store' if not path.startswith(('/cover/', '/f/')) else 'private, max-age=3600')
        return resp


app.add_middleware(Gate)


# ---------------------------------------------------------------- helpers
def is_shared(request):
    return auth.is_shared(request.state.user)


def no_shared(request):
    if is_shared(request):
        raise HTTPException(403, 'Not available with the shared yearly login')


def perms(request):
    """What the signed-in user may do (access.py), read once per request."""
    if not hasattr(request.state, 'perms'):
        request.state.perms = access.of_user(request.state.user) if request.state.user else frozenset()
    return request.state.perms


def can(request, *keys):
    """Has the user any of these permissions?"""
    return not perms(request).isdisjoint(keys)


def need(request, *keys):
    if not can(request, *keys):
        raise HTTPException(403, 'Your account does not have access to this')


def is_admin(request):
    u = request.state.user
    return bool(u and u['role'] == 'admin' and not auth.is_shared(u))


def need_admin(request):
    """Accounts and profiles only; everything else goes by permission."""
    if not is_admin(request):
        raise HTTPException(403, 'Administrators only')


def sees_all(request):
    """Hidden records, notes and history."""
    return can(request, 'private')


def reader_of(request):
    """The user whose reading is remembered, or None."""
    return request.state.user if can(request, 'reading') and not is_shared(request) else None


def open_import(w):
    """An import waiting for approval that is not proposed as hidden."""
    return w['visibility'] == 'pending' and w['vis_after'] != 'hidden'


def visible(request, w):
    if w['visibility'] == 'pending':
        return can(request, 's_imports') and (open_import(w) or sees_all(request))
    return w['visibility'] == 'public' or sees_all(request)


def can_edit(request, w):
    """Imports are edited by whoever approves them, the rest of the catalog with the permission to edit."""
    return visible(request, w) and can(request, 's_imports' if w['visibility'] == 'pending' else 'edit')


def need_edit(request, wid):
    w = get_work(request, wid)
    if not can_edit(request, w):
        raise HTTPException(403, 'Your account cannot edit this record')
    return w


def may_take_file(request, f):
    """May this catalogued file be attached to another record? Not one that only hidden records or the Personal folder hold."""
    if sees_all(request):
        return True
    return not files.private(f['path']) and not db.get().execute(
        "SELECT 1 FROM work_files wf JOIN works w ON w.id=wf.work_id WHERE wf.file_id=? AND w.visibility<>'public'", (f['id'],)).fetchone()


def audit(request, action, target, detail=''):
    u = request.state.user
    with db.tx() as c:
        c.execute('INSERT INTO audit(at,user,action,target,detail) VALUES (?,?,?,?,?)',
                  (auth.now(), u['username'] if u else '', action, str(target), detail[:4000] if isinstance(detail, str) else json.dumps(detail)[:4000]))
    jobs.schedule_csv()


def human_size(n):
    n = n or 0
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit in ('B', 'KB') else f'{n:.1f} {unit}'
        n /= 1024


def authors_short(w):
    au = jl(w['authors'])
    fam = [files.family(a) for a in au]
    if not fam:
        return ''
    s = fam[0] if len(fam) == 1 else f'{fam[0]} & {fam[1]}' if len(fam) == 2 else f'{fam[0]} et al.'
    return s + (' (ed.)' if w['editors_only'] and len(fam) == 1 else ' (eds.)' if w['editors_only'] else '')


def display_name(a):
    """'Family, Given' -> 'Given Family' for reading."""
    if ',' in a:
        fam, given = [x.strip() for x in a.split(',', 1)]
        return f'{given} {fam}'.strip()
    return a


def params_of(request):
    """Query string -> dict; multi-value keys become lists."""
    qp = request.query_params
    out = {k: qp.get(k) for k in qp.keys() if k not in search.MULTI}
    for k in search.MULTI:
        out[k] = qp.getlist(k)
    return out


def qs(params, **change):
    """Rebuild a query string with changes. change value None removes the key; for list keys pass ('toggle', v)."""
    p = {k: (list(v) if isinstance(v, list) else v) for k, v in params.items()}
    for k, v in change.items():
        if isinstance(v, tuple) and v[0] == 'toggle':
            cur = p.get(k) or []
            p[k] = [x for x in cur if x != v[1]] if v[1] in cur else cur + [v[1]]
        elif v is None:
            p.pop(k, None)
        else:
            p[k] = v
    if 'page' not in change:
        p.pop('page', None)
    pairs = []
    for k, v in p.items():
        if isinstance(v, list):
            pairs += [(k, x) for x in v if x not in ('', None)]
        elif v not in ('', None):
            pairs.append((k, v))
    return urlencode(pairs)


_nav_cache = {'t': 0, 'admin': None, 'data': None}


def nav_data(admin):
    """Counts for the side navigation; cached for 30 s."""
    if _nav_cache['data'] and _nav_cache['admin'] == admin and time.time() - _nav_cache['t'] < 30:
        return _nav_cache['data']
    con = db.get()
    vis = "AND w.visibility<>'pending'" if admin else "AND w.visibility='public'"
    forms = dict(con.execute(f"SELECT form, count(*) FROM works w WHERE 1 {vis} GROUP BY form").fetchall())
    fts = con.execute(f"""SELECT f.filetype, count(DISTINCT wf.work_id) FROM files f JOIN work_files wf ON wf.file_id=f.id
        JOIN works w ON w.id=wf.work_id WHERE wf.role IN ('primary','alternative') {vis} GROUP BY f.filetype ORDER BY 2 DESC""").fetchall()
    themes = con.execute(f"""SELECT t.id, t.label, t.form, (SELECT count(DISTINCT coalesce('s'||w.series_id, 'w'||w.id))
        FROM work_themes wt JOIN works w ON w.id=wt.work_id WHERE wt.theme_id=t.id {vis}) n
        FROM themes t ORDER BY t.form DESC, t.label""").fetchall()
    tags = con.execute(f"""SELECT t.id, t.name, count(w.id) n FROM tags t JOIN work_tags wt ON wt.tag_id=t.id
        JOIN works w ON w.id=wt.work_id WHERE 1 {vis} GROUP BY t.id ORDER BY t.name COLLATE NOCASE""").fetchall()
    total = con.execute(f"SELECT count(*) FROM works w WHERE 1 {vis}").fetchone()[0]
    titles = con.execute(f"SELECT count(DISTINCT coalesce('s'||series_id, 'w'||id)) FROM works w WHERE 1 {vis}").fetchone()[0]
    n_authors = con.execute(f'''SELECT count(DISTINCT lower(trim(j.value))) FROM works w, json_each(w.authors) j
        WHERE trim(j.value) <> '' {vis}''').fetchone()[0]
    n_series = con.execute(f"SELECT count(DISTINCT w.series_id) FROM works w WHERE w.series_id IS NOT NULL {vis}").fetchone()[0]
    counts = dict(authors=n_authors, themes=sum(1 for t in themes if t['n']), tags=len(tags), series=n_series)
    data = dict(forms=forms, fts=fts, themes=themes, tags=tags, total=total, titles=titles, counts=counts)
    _nav_cache.update(t=time.time(), admin=admin, data=data)
    return data


def bust_nav():
    _nav_cache['data'] = None


def ctx(request, **kw):
    admin = sees_all(request)
    base = dict(request=request, user=request.state.user, admin=is_admin(request), can=lambda *k: can(request, *k), settings_on=can(request, *access.SETTINGS), shared=is_shared(request), csrf=(request.state.sess['csrf'] if request.state.sess else ''),
                site=db.setting('site_title', config.SITE_TITLE), areas=config.AREAS, version=VERSION, av=asset_v(),
                nav=nav_data(admin) if request.state.user else None, params=params_of(request), qs=qs,
                authors_short=authors_short, display_name=display_name, human_size=human_size, jl=jl,
                viewable={} if is_shared(request) else config.VIEWABLE, reading_n=reading.count(reader_of(request), admin))
    base.update(kw)
    return base


def get_work(request, wid):
    w = db.get().execute('''SELECT w.*, s.name series_name, s.kind series_kind FROM works w
                            LEFT JOIN series s ON s.id=w.series_id WHERE w.id=?''', (wid,)).fetchone()
    if not w or not visible(request, w):
        raise HTTPException(404, 'Not found')
    return w


def get_file(request, fid):
    con = db.get()
    f = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
    if not f:
        raise HTTPException(404, 'Not found')
    works = con.execute('SELECT w.visibility, w.vis_after FROM work_files wf JOIN works w ON w.id=wf.work_id WHERE wf.file_id=?', (fid,)).fetchall()
    if not (any(visible(request, w) for w in works) if works else can(request, 's_unlinked') and (sees_all(request) or not files.private(f['path']))):
        raise HTTPException(404, 'Not found')
    return f


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if not getattr(request.state, 'user', None) and exc.status_code in (401, 403):
        return RedirectResponse('/login', 303)
    if request.url.path.startswith(('/f/', '/cover/', '/comic/', '/api/', '/progress/')):
        return Response(str(exc.detail), exc.status_code)
    return tpl.TemplateResponse(request, 'error.html', ctx(request, code=exc.status_code, message=exc.detail), status_code=exc.status_code)


# ---------------------------------------------------------------- login
@app.get('/favicon.ico')
def favicon(request: Request):
    svg = (HERE / 'static' / 'favicon.svg').read_text().replace('#0082c4', palette.shades(palette.of(request.state.user))['icon'])
    return Response(svg, media_type='image/svg+xml', headers={'Cache-Control': 'private, max-age=86400'})


@app.get('/healthz')
def healthz():
    return {'ok': True, 'version': VERSION}


@app.get('/login', response_class=HTMLResponse)
def login_page(request: Request, next: str = '/'):
    if request.state.user:
        return RedirectResponse('/', 303)
    return tpl.TemplateResponse(request, 'login.html', dict(request=request, site=db.setting('site_title', config.SITE_TITLE),
                                                            next=next, error=None, user=None, nav=None, admin=False, csrf=''))


@app.post('/login')
def login_post(request: Request, username: str = Form(''), password: str = Form(''), next: str = Form('/')):
    try:
        token, u = auth.login(username, password, auth.client_ip(request), request.headers.get('user-agent'))
    except ValueError as e:
        log.info('login failed for %r from %s', username, auth.client_ip(request))
        return tpl.TemplateResponse(request, 'login.html', dict(request=request, site=db.setting('site_title', config.SITE_TITLE),
                                    next=next, error=str(e), user=None, nav=None, admin=False, csrf=''), status_code=401)
    resp = RedirectResponse(local_path(next), 303)
    auth.set_cookie(resp, token)
    return resp


def local_path(p):
    """Where to go next, only within this site."""
    return p if p.startswith('/') and not p.startswith(('//', '/\\')) else '/'


@app.get('/welcome', response_class=HTMLResponse)
def welcome(request: Request, next: str = '/'):
    """What the shared yearly login reads once in each session, before anything else opens (see Gate)."""
    if not is_shared(request) or request.state.sess['welcomed']:
        return RedirectResponse(local_path(next), 303)
    return tpl.TemplateResponse(request, 'welcome.html', dict(request=request, site=db.setting('site_title', config.SITE_TITLE),
                                                              next=next, csrf=request.state.sess['csrf']))


@app.post('/welcome')
def welcome_read(request: Request, next: str = Form('/')):
    auth.set_welcomed(request.state.sess)
    return RedirectResponse(local_path(next), 303)


@app.post('/logout')
def logout(request: Request):
    auth.logout(request)
    resp = RedirectResponse('/login', 303)
    resp.delete_cookie(auth.COOKIE, path='/')
    return resp


# ---------------------------------------------------------------- browse / search
@app.get('/', response_class=HTMLResponse)
def dashboard(request: Request):
    """The first page: what the user is reading, the latest records, and for whoever has settings what needs attention."""
    if request.url.query:       # the catalog was here before: old links and bookmarks still work
        return RedirectResponse(f'/all?{request.url.query}', 307)
    if not can(request, 'dashboard'):
        return RedirectResponse('/all', 303)
    user, admin = reader_of(request), sees_all(request)
    now, progress = reading.current(user, admin) if user else ([], {})
    latest = search.run({'sort': 'added'}, admin)[0][:DASH_N]
    kw = {}
    if can(request, *access.SETTINGS):
        kw = dict(scount=settings_routes.counts(admin), stats=settings_routes.overview(admin),
                  folder=reminder.pending()[1] if can(request, 's_folder') else 0, in_bin=jobs.bin_count() if can(request, 's_bin') else 0)
    return tpl.TemplateResponse(request, 'dashboard.html', ctx(request, now=now[:DASH_N], more=len(now) > DASH_N, latest=latest,
                                progress={**reading.of_works(user, [r['id'] for r in latest]), **progress},
                                theme_labels=dict((r['id'], r['label']) for r in db.get().execute('SELECT id,label FROM themes')), **kw))


@app.get('/all', response_class=HTMLResponse)
def browse(request: Request):
    p = params_of(request)
    view = p.get('view') or request.cookies.get('ler_view') or 'list'
    rows, total, page, per, err = search.run(p, sees_all(request))
    themes = dict((r['id'], r['label']) for r in db.get().execute('SELECT id,label FROM themes'))
    tags = dict((str(r['id']), r['name']) for r in db.get().execute('SELECT id,name FROM tags'))
    series = None
    if p.get('series'):
        series = db.get().execute('SELECT * FROM series WHERE id=?', (search.to_int(p['series']),)).fetchone()
    resp = tpl.TemplateResponse(request, 'browse.html', ctx(request, rows=rows, total=total, page=page, per=per, err=err,
                                progress=reading.of_works(reader_of(request), [r['id'] for r in rows]),
                                view=view, theme_labels=themes, tag_labels=tags, series=series,
                                pages=(total + per - 1) // per))
    if p.get('view') in ('list', 'gallery'):
        resp.set_cookie('ler_view', p['view'], max_age=365 * 86400, samesite='lax', secure=config.COOKIE_SECURE)
    return resp


def no_reading(request):
    no_shared(request)
    need(request, 'reading')


def _reading_opts(q):
    """The reading list's own filter and order, out of the query or a form."""
    show, sort = q.get('show'), q.get('sort')
    return show if show in reading.SHOW else 'reading', sort if sort in reading.ORDER else 'at'


@app.get('/reading', response_class=HTMLResponse)
def reading_list(request: Request, marked: str = ''):
    no_reading(request)
    user, admin = request.state.user, sees_all(request)
    show, sort = _reading_opts(request.query_params)
    rows, progress = reading.current(user, admin, show, sort)
    themes = dict((r['id'], r['label']) for r in db.get().execute('SELECT id,label FROM themes'))
    undo = reading.marked(user, [int(x) for x in marked.split(',') if x.isdigit()][:READING_UNDO]) if marked else None
    return tpl.TemplateResponse(request, 'reading.html', ctx(request, rows=rows, progress=progress, theme_labels=themes, undo=undo, marked=marked,
                                texts={w['id']: t for w, t in search.record_texts(db.get(), admin, 'w.id IN (SELECT value FROM json_each(?))', (json.dumps([r['id'] for r in rows]),))},
                                show=show, sort=sort, some=bool(rows) or reading.count(user, admin, 'p.done>=0') > 0))


READING_UNDO = 500      # files named in the address of the page after a bulk action


@app.post('/reading')
async def reading_mark(request: Request):
    """Mark records of the list as read or unread, or take the last mark back."""
    no_reading(request)
    form = await request.form()
    user, action = request.state.user, form.get('action')
    ints = lambda v: [int(x) for x in v if str(x).isdigit() and len(str(x)) < 16]
    show, sort = _reading_opts(form)
    back = {k: v for k, v, usual in (('show', show, 'reading'), ('sort', sort, 'at')) if v != usual}
    if action == 'undo':
        reading.undo(user, ints(str(form.get('files') or '').split(','))[:READING_UNDO])
    elif action in ('read', 'unread'):
        fids = reading.mark_works(user, sees_all(request), ints(form.getlist('id')), action == 'read')
        if 0 < len(fids) <= READING_UNDO:
            back['marked'] = ','.join(map(str, fids))
    else:
        raise HTTPException(400, 'Unknown action')
    return RedirectResponse('/reading' + ('?' + urlencode(back, safe=',') if back else ''), 303)


@app.post('/progress/{fid}')
async def progress_save(request: Request, fid: int):
    """The reader reports where the user is: {"loc": place in the file, "frac": 0–1, "page": its number, if it has pages},
    or {"read": true} on opening something of one or two pages."""
    no_reading(request)
    get_file(request, fid)
    try:
        d = await request.json()
        if d.get('read') is True:
            reading.mark_read(request.state.user, fid)
            return Response(status_code=204)
        loc, frac = str(d.get('loc') or '')[:2000], float(d.get('frac'))
        page = None if d.get('page') is None else int(d['page'])
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise HTTPException(400, 'Not a reading position')
    if not 0 <= frac <= 1:
        raise HTTPException(400, 'Not a reading position')
    reading.save(request.state.user, fid, loc, frac, page)
    return Response(status_code=204)


@app.post('/progress/{fid}/done')
def progress_done(request: Request, fid: int, done: int = Form(...), to: int = Form(...)):
    """The status box on a record page."""
    no_reading(request)
    get_file(request, fid)
    if done:
        reading.mark_read(request.state.user, fid)
    else:
        reading.forget(request.state.user, fid)
    return RedirectResponse(f'/w/{to}', 303)


@app.get('/search', response_class=HTMLResponse)
def advanced(request: Request):
    con = db.get()
    langs = [r[0] for r in con.execute("SELECT language FROM works WHERE visibility<>'pending' AND coalesce(language,'')<>'' GROUP BY 1 ORDER BY count(*) DESC")]
    fts = [r[0] for r in con.execute("SELECT filetype FROM files GROUP BY 1 ORDER BY count(*) DESC")]
    years = con.execute("SELECT min(year), max(year) FROM works WHERE visibility<>'pending'").fetchone()
    return tpl.TemplateResponse(request, 'search.html', ctx(request, langs=langs, filetypes=fts, types=config.TYPES, years=years))


@app.get('/series', response_class=HTMLResponse)
def series_list(request: Request):
    need(request, 'series')
    admin = sees_all(request)
    vis = "AND w.visibility<>'pending'" if admin else "AND w.visibility='public'"
    con = db.get()
    rows = con.execute(f'''SELECT s.*, count(w.id) n, min(w.year) y1, max(w.year) y2, max(w.date_added) added FROM series s
        JOIN works w ON w.series_id=s.id WHERE 1 {vis} GROUP BY s.id''').fetchall()
    rows, sort = _sorted(rows, 'name', SERIES_SORTS, request.query_params.get('sort'))
    texts = {}      # what the search field looks at: every field of the records in a series
    for w, t in search.record_texts(con, admin, 'w.series_id IS NOT NULL'):
        texts.setdefault(w['series_id'], []).append(t)
    return tpl.TemplateResponse(request, 'series.html', ctx(request, series=rows, sort=sort, sorts=[(k, v[0]) for k, v in SERIES_SORTS.items()],
                                texts={k: ' '.join(dict.fromkeys(' '.join(v).split())) for k, v in texts.items()}))


def _sorted(rows, name, sorts, sort):
    """Rows of a list page in the order asked for, and that order: by name, or newest / largest first with empty ones last."""
    sort = sort if sort in sorts else 'name'
    fold = lambda r: unicodedata.normalize('NFKD', r[name]).encode('ascii', 'ignore').decode().lower().lstrip(" '\"(")
    rows = sorted(rows, key=fold)
    col = sorts[sort][1]
    if col:
        rows = sorted([r for r in rows if r[col]], key=lambda r: r[col], reverse=True) + [r for r in rows if not r[col]]
    return rows, sort


@app.get('/find/{kind}')
def find_by_record(request: Request, kind: str, q: str = '', form: str = ''):
    """The authors, themes or tags of the records that match: for the search field of those lists, when no name matches."""
    words = search.fold(q[:200]).replace(',', ' ').replace(';', ' ').split()
    if kind not in ('authors', 'themes', 'tags'):
        raise HTTPException(404)
    need(request, kind)
    if not words:
        return []
    con, names = db.get(), set()
    where, args = ('w.form=?', (form,)) if form in config.FORMS else ('1', ())
    hits = [w for w, t in search.record_texts(con, sees_all(request), where, args) if all(x in t for x in words)]
    if kind == 'authors':
        return sorted({a.strip() for w in hits for a in jl(w['authors'])})
    sql = ('SELECT DISTINCT t.label FROM themes t JOIN work_themes x ON x.theme_id=t.id' if kind == 'themes'
           else 'SELECT DISTINCT t.name FROM tags t JOIN work_tags x ON x.tag_id=t.id')
    return [r[0] for r in con.execute(sql + ' WHERE x.work_id IN (SELECT value FROM json_each(?))', (json.dumps([w['id'] for w in hits]),))]


def _index_page(request, kind, heading, noun, rows, name, href, sorts, extra=None, group=None, form=''):
    """The authors, themes and tags lists. `sorts` maps ?sort= to (label, key of the row or None for A–Z); newest or
    largest first, names without a value last. `extra` maps a sort to the text shown next to the record count.
    `form` is the fiction / non-fiction filter in use; the rows passed in are already filtered by it."""
    rows, sort = _sorted(rows, name, sorts, request.query_params.get('sort'))
    show = (extra or {}).get(sort, lambda r: '')
    item = lambda r: (r[name], r['n'], href(r), show(r))
    groups = [(label, [item(r) for r in rows if test(r)]) for label, test in group] if group else None
    groups = [g for g in groups if g[1]] if groups else None
    return tpl.TemplateResponse(request, 'index.html', ctx(request, kind=kind, heading=heading, noun=noun, groups=groups,
                                items=[item(r) for r in rows], sort=sort, sorts=[(k, v[0]) for k, v in sorts.items()], form=form))


BY_NAME = {'name': ('A-Z', None), 'count': ('Records', 'n')}
SERIES_SORTS = {**BY_NAME, 'added': ('Added', 'added'), 'published': ('Published', 'y2')}


def _form_filter(request):
    """?form= of the list pages: 'fiction', 'non-fiction' or '' for all."""
    form = request.query_params.get('form')
    return form if form in config.FORMS else ''


@app.get('/authors', response_class=HTMLResponse)
def authors_index(request: Request):
    """Every author/editor name with the number of records that list it. "Read" is the signed-in user's own reading;
    "shared" comes from the activity log and is offered to those who make or manage share links."""
    need(request, 'authors')
    admin = sees_all(request)
    vis = "AND w.visibility<>'pending'" if admin else "AND w.visibility='public'"
    form = _form_filter(request)
    rows = db.get().execute(f'''SELECT trim(j.value) name, count(DISTINCT w.id) n, max(w.date_added) added, max(w.year) published,
            max(r.at) read, max(s.at) shared
        FROM works w JOIN json_each(w.authors) j
        LEFT JOIN reads r ON r.work_id=w.id AND r.user_id=?
        LEFT JOIN (SELECT CAST(substr(target, 6) AS INTEGER) wid, max(at) at FROM audit WHERE action='share-create' GROUP BY 1) s ON s.wid=w.id
        WHERE trim(j.value) <> '' {vis} AND (?='' OR w.form=?) GROUP BY trim(j.value) COLLATE NOCASE''',
        (request.state.user['id'], form, form)).fetchall()
    sorts = {**BY_NAME, 'added': ('Added', 'added'), 'published': ('Published', 'published'),
             'read': ('Read', 'read')}
    if can(request, 'share', 's_shares'):
        sorts['shared'] = ('Shared', 'shared')
    day = lambda k: lambda r: (str(r[k]) if r[k] else '')[:10]
    return _index_page(request, 'authors', 'Authors', 'author', rows, 'name',
                       lambda r: '/all?' + qs({}, author='"' + r['name'].replace('"', '') + '"', form=form or None), sorts,
                       extra={k: day(k) for k in ('added', 'published', 'read', 'shared')}, form=form)


@app.get('/themes', response_class=HTMLResponse)
def themes_index(request: Request):
    need(request, 'themes')
    vis = "AND w.visibility<>'pending'" if sees_all(request) else "AND w.visibility='public'"
    rows = db.get().execute(f'''SELECT t.id, t.label, t.form, count(DISTINCT w.id) n FROM themes t
        LEFT JOIN work_themes wt ON wt.theme_id=t.id LEFT JOIN works w ON w.id=wt.work_id {vis}
        GROUP BY t.id''').fetchall()
    form = _form_filter(request)        # a theme is itself fiction or non-fiction
    if form:
        rows = [r for r in rows if (r['form'] == 'fiction') == (form == 'fiction')]
    return _index_page(request, 'themes', 'Themes', 'theme', rows, 'label', lambda r: '/all?theme=' + r['id'], BY_NAME,
                       group=[('Non-fiction', lambda r: r['form'] != 'fiction'), ('Fiction genres', lambda r: r['form'] == 'fiction')], form=form)


@app.get('/tags', response_class=HTMLResponse)
def tags_index(request: Request):
    need(request, 'tags')
    vis = "AND w.visibility<>'pending'" if sees_all(request) else "AND w.visibility='public'"
    form = _form_filter(request)
    rows = db.get().execute(f'''SELECT t.id, t.name, count(w.id) n FROM tags t JOIN work_tags wt ON wt.tag_id=t.id
        JOIN works w ON w.id=wt.work_id WHERE (?='' OR w.form=?) {vis} GROUP BY t.id''', (form, form)).fetchall()
    return _index_page(request, 'tags', 'Tags', 'tag', rows, 'name', lambda r: '/all?' + qs({}, tag=str(r['id']), form=form or None), BY_NAME, form=form)


@app.get('/folders', response_class=HTMLResponse)
def folders(request: Request, path: str = ''):
    need(request, 'folders')
    path = path.strip('/')
    con = db.get()
    vis = "AND w.visibility<>'pending'" if sees_all(request) else "AND w.visibility='public'"
    like = (path + '/') if path else ''
    rows = con.execute(f'''SELECT f.id, f.path, f.filetype, f.size, f.missing, wf.role, w.id wid, w.title, w.visibility
        FROM files f LEFT JOIN work_files wf ON wf.file_id=f.id LEFT JOIN works w ON w.id=wf.work_id
        WHERE f.path LIKE ? ESCAPE '\\' AND f.path NOT LIKE '@staging/%' AND coalesce(w.visibility,'') <> 'pending' {'' if sees_all(request) else 'AND w.id IS NOT NULL ' + vis}''',
        (like.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%',)).fetchall()
    sub, here = {}, []
    for r in rows:
        rest = r['path'][len(like):]
        if '/' in rest:
            name = rest.split('/', 1)[0]
            d = sub.setdefault(name, {'n': 0, 'size': 0})
            d['n'] += 1; d['size'] += r['size'] or 0
        else:
            here.append(r)
    crumbs = []
    acc = []
    for part in (path.split('/') if path else []):
        acc.append(part); crumbs.append((part, '/'.join(acc)))
    key = lambda s: [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', s)]
    return tpl.TemplateResponse(request, 'folders.html', ctx(request, fpath=path, crumbs=crumbs,
                                subs=sorted(sub.items(), key=lambda x: key(x[0])), here=sorted(here, key=lambda r: key(r['path']))))


# ---------------------------------------------------------------- record
def work_files(wid):
    return db.get().execute('''SELECT f.*, wf.role, wf.note FROM work_files wf JOIN files f ON f.id=wf.file_id
        WHERE wf.work_id=? ORDER BY CASE wf.role WHEN 'primary' THEN 0 WHEN 'alternative' THEN 1 WHEN 'part' THEN 2 ELSE 3 END, f.path''', (wid,)).fetchall()


@app.get('/w/{wid}', response_class=HTMLResponse)
def record(request: Request, wid: int, edit: int = 0):
    w = get_work(request, wid)
    con = db.get()
    fl = work_files(wid)
    th = con.execute('''SELECT t.* FROM work_themes wt JOIN themes t ON t.id=wt.theme_id WHERE wt.work_id=?
                        ORDER BY wt.score DESC''', (wid,)).fetchall()
    tg = con.execute('SELECT t.* FROM work_tags wt JOIN tags t ON t.id=wt.tag_id WHERE wt.work_id=? ORDER BY t.name COLLATE NOCASE', (wid,)).fetchall()
    sentence = db.setting('cite_sentence_case', '1') == '1'
    ref_text, ref_html = cite.apa(w, w['series_name'], sentence)
    siblings = []
    if w['series_id']:
        siblings = con.execute(f'''SELECT id, title, series_index, year FROM works WHERE series_id=? {"AND visibility<>'pending'" if sees_all(request) else "AND visibility='public'"}
            ORDER BY CAST(series_index AS REAL), series_index, year''', (w['series_id'],)).fetchall()
    editable = can_edit(request, w)
    editing = bool(edit) and editable
    extra = {}
    if editing:
        # names only hidden records use are not suggested to those who cannot see these
        pub = lambda table, mine: '' if sees_all(request) else f" WHERE EXISTS (SELECT 1 FROM {table} AND w.visibility='public') OR NOT EXISTS (SELECT 1 FROM {table}) OR {mine}"
        extra = dict(all_themes=con.execute('SELECT * FROM themes ORDER BY form DESC, label').fetchall(),
                     all_tags=[r[0] for r in con.execute('SELECT t.name FROM tags t' + pub('work_tags x JOIN works w ON w.id=x.work_id WHERE x.tag_id=t.id', 0) + ' ORDER BY t.name COLLATE NOCASE')],
                     all_series=con.execute('SELECT s.id, s.name FROM series s' + pub('works w WHERE w.series_id=s.id', f"s.id={w['series_id'] or 0}") + ' ORDER BY s.name COLLATE NOCASE').fetchall(),
                     types=config.TYPES, std_names={f['id']: standard_path(w, f, fl) for f in fl})
    hist = con.execute("SELECT * FROM audit WHERE target=? ORDER BY id DESC LIMIT 20", (f'work:{wid}',)).fetchall() if sees_all(request) else []
    imp = con.execute('SELECT * FROM imports WHERE work_id=?', (wid,)).fetchone() if w['visibility'] == 'pending' else None
    if imp:
        extra.update(imp=imp, imp_warn=json.loads(imp['warnings'] or '[]') if sees_all(request) else settings_routes.open_warnings(json.loads(imp['warnings'] or '[]')), imp_details=json.loads(imp['details'] or '{}'),
                     target_folder=importer.target_folder(con, w))
    first = next((f['id'] for f in fl if f['role'] == 'primary'), fl[0]['id'] if fl else None)
    extra['cover_size'] = files.cover_size(w['cover'], first)
    return tpl.TemplateResponse(request, 'record.html', ctx(request, w=w, files=fl, themes=th, tags=tg, ref_text=ref_text,
                                ref_html=ref_html, siblings=siblings, editing=editing, editable=editable, history=hist,
                                pr=reading.of_works(reader_of(request), [wid]).get(wid),
                                loss=reading.loss(request.state.user, reading.main_file(con, wid)) if editable else '',
                                msg=request.query_params.get('msg'), **extra))


standard_path = tools.standard_path


def clean_list(text, sep='\n'):
    return [x.strip() for x in re.split(sep, text or '') if x.strip()]


@app.post('/w/{wid}')
async def record_save(request: Request, wid: int):
    w = need_edit(request, wid)
    f = await request.form()
    g = lambda k: (f.get(k) or '').strip()
    admin = sees_all(request)       # without it, notes and visibility stay as they are
    year = search.to_int(g('year'))
    authors = clean_list(g('authors'))
    keywords = clean_list(g('keywords'), r'[,;\n]')
    con = db.get()
    before = dict(w)
    pending = w['visibility'] == 'pending'
    with db.tx() as c:
        if pending and admin:
            c.execute('UPDATE works SET vis_after=? WHERE id=?', ('hidden' if f.get('hidden') else 'public', wid))
        series_id = search.to_int(g('series_id')) or None
        if g('series_new'):
            c.execute('INSERT OR IGNORE INTO series(name,kind,source) VALUES (?,?,?)', (g('series_new'), g('series_kind') or 'collection', 'manual'))
            series_id = c.execute('SELECT id FROM series WHERE name=?', (g('series_new'),)).fetchone()[0]
        c.execute('''UPDATE works SET type=?, form=?, title=?, subtitle=?, authors=?, editors_only=?, year=?, edition=?, volume=?,
            publisher=?, container=?, doi=?, isbn=?, language=?, area=?, keywords=?, visibility=?, needs_review=?, summary=?, notes=?, url=?,
            series_id=?, series_index=?, updated_at=? WHERE id=?''',
            (g('type') or None, g('form') if g('form') in config.FORMS else 'non-fiction', g('title') or 'Untitled', g('subtitle'),
             json.dumps(authors, ensure_ascii=False), 1 if f.get('editors_only') else 0, year, g('edition'), g('volume'),
             g('publisher'), g('container'), g('doi'), g('isbn'), g('language'), g('area') or None,
             json.dumps(keywords, ensure_ascii=False), w['visibility'] if pending or not admin else 'hidden' if f.get('hidden') else 'public', 1 if f.get('needs_review') else 0,
             g('summary').replace('\r\n', '\n'), g('notes') if admin else w['notes'], files.web_url(g('url')), series_id, g('series_index') or None, auth.now(), wid))
        # themes: checked boxes + optional new theme
        chosen = set(f.getlist('theme'))
        if g('theme_new'):
            tid = re.sub(r'[^a-z0-9]+', '-', g('theme_new').lower()).strip('-')[:40] or 'theme'
            c.execute('INSERT OR IGNORE INTO themes(id,label,form,keywords) VALUES (?,?,?,?)', (tid, g('theme_new'), g('form') or 'non-fiction', '[]'))
            chosen.add(tid)
        old = {r[0] for r in c.execute('SELECT theme_id FROM work_themes WHERE work_id=?', (wid,))}
        for t in old - chosen:
            c.execute('DELETE FROM work_themes WHERE work_id=? AND theme_id=?', (wid, t))
        for t in chosen - old:
            c.execute("INSERT OR IGNORE INTO work_themes(work_id,theme_id,score,source) VALUES (?,?,9,'manual')", (wid, t))
        # tags: comma separated names, created when new
        c.execute('DELETE FROM work_tags WHERE work_id=?', (wid,))
        for name in clean_list(g('tags'), r'[,;\n]'):
            c.execute('INSERT OR IGNORE INTO tags(name) VALUES (?)', (name[:80],))
            tag_id = c.execute('SELECT id FROM tags WHERE name=?', (name[:80],)).fetchone()[0]
            c.execute('INSERT OR IGNORE INTO work_tags(work_id,tag_id) VALUES (?,?)', (wid, tag_id))
        # file roles
        main = reading.main_file(c, wid)
        for key in f.keys():
            m = re.fullmatch(r'role_(\d+)', key)
            if m and f[key] in ('primary', 'alternative', 'part', 'ancillary'):
                c.execute('UPDATE work_files SET role=? WHERE work_id=? AND file_id=?', (f[key], wid, int(m.group(1))))
        if f.get('primary'):
            pid = search.to_int(f['primary'])
            c.execute("UPDATE work_files SET role='alternative' WHERE work_id=? AND role='primary' AND file_id<>?", (wid, pid))
            c.execute("UPDATE work_files SET role='primary' WHERE work_id=? AND file_id=?", (wid, pid))
        reading.main_changed(c, wid, main)
        db.refresh_work_derived(c, wid)
        db.reindex(c, wid)
    after = dict(con.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone())
    changed = {k: [before.get(k), after.get(k)] for k in after if before.get(k) != after.get(k) and k not in ('updated_at', 'themes')}
    audit(request, 'edit', f'work:{wid}', changed)
    bust_nav()
    if pending and f.get('then') == 'approve':
        imp = con.execute('SELECT id FROM imports WHERE work_id=?', (wid,)).fetchone()
        if imp:
            importer.queue([imp['id']], 'approve', request.state.user['username'])
            return RedirectResponse('/settings/imports?msg=' + quote('Saved and approved: moving into the library'), 303)
    return RedirectResponse(f'/w/{wid}?edit=1&msg=Saved', 303)


@app.post('/w/{wid}/lookup')
async def record_lookup(request: Request, wid: int):
    """Fill from reference: look up a DOI, ISBN, EAN, ASIN or APA reference and return the fields found (nothing is saved)."""
    w = need_edit(request, wid)
    d = await request.json()
    ref = str(d.get('ref') or '')[:2000]
    found, source = await run_in_threadpool(importer.lookup_reference, ref)
    if not found:
        return JSONResponse({'error': source}, 404)
    found.pop('subjects', None)
    text = db.get().execute("""SELECT t.text FROM work_files wf JOIN file_text t ON t.file_id=wf.file_id WHERE wf.work_id=?
                               ORDER BY wf.role='primary' DESC""", (wid,)).fetchone()
    about, origin = await run_in_threadpool(importer.published_summary, found, text[0] if text else '')
    if about:
        found['summary'] = about
        source += f'; summary: {origin}'
    fields = []
    for k, label in (('type', 'Type'), ('title', 'Title'), ('subtitle', 'Subtitle'), ('authors', 'Authors'), ('editors_only', 'Editors'),
                     ('year', 'Year'), ('publisher', 'Publisher'), ('container', 'In'), ('volume', 'Volume'), ('doi', 'DOI'),
                     ('isbn', 'ISBN'), ('language', 'Language'), ('summary', 'Summary')):
        if k not in found:
            continue
        new = found[k]
        cur = jl(w[k]) if k == 'authors' else w[k]
        if k == 'type' and new not in config.TYPES:
            continue
        fields.append({'key': k, 'label': label, 'new': '\n'.join(new) if isinstance(new, list) else new,
                       'cur': '\n'.join(cur) if isinstance(cur, list) else ('' if cur is None else cur)})
    return JSONResponse({'source': source, 'fields': fields})


@app.post('/w/{wid}/files')
async def record_files(request: Request, wid: int):
    """File actions from the edit view: rename to standard, move to BIN, detach, attach by path."""
    need(request, 'files')
    w = need_edit(request, wid)
    if w['visibility'] == 'pending':
        return RedirectResponse(f'/w/{wid}?msg=' + quote('Files of an import move when it is approved'), 303)
    f = await request.form()
    action, fid = f.get('action'), search.to_int(f.get('file_id'))
    con = db.get()
    msg = ''
    if fid and not con.execute('SELECT 1 FROM work_files WHERE work_id=? AND file_id=?', (wid, fid)).fetchone():
        raise HTTPException(404, 'Not a file of this record')
    try:
        if action == 'rename_all' or action == 'rename':
            done, problems = tools.rename_to_standard(wid, None if action == 'rename_all' else {fid})
            for a, b in done:
                audit(request, 'rename-file', f'work:{wid}', {'from': a, 'to': b})
            msg = f'{len(done)} file(s) renamed' + (' · not renamed: ' + '; '.join(problems) if problems else '')
        elif action == 'bin' and fid:
            fr = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
            dst = files.move_to_bin(fr['path'], 'deleted from website')
            with db.tx() as c:
                c.execute('''INSERT INTO removed_files(path,name,sha256,size,date_added,reason,moved_to,removed_at)
                             VALUES (?,?,?,?,?,?,?,?)''', (fr['path'], fr['name'], fr['sha256'], fr['size'], fr['date_added'], 'deleted', str(dst), auth.now()))
                c.execute('DELETE FROM work_files WHERE file_id=?', (fid,))
                c.execute('DELETE FROM files WHERE id=?', (fid,))
                c.execute('DELETE FROM file_text WHERE file_id=?', (fid,))
                db.refresh_work_derived(c, wid); db.reindex(c, wid)
            audit(request, 'bin-file', f'work:{wid}', fr['path'])
            msg = 'File moved to the BIN'
        elif action == 'detach' and fid:
            with db.tx() as c:
                c.execute('DELETE FROM work_files WHERE work_id=? AND file_id=?', (wid, fid))
                db.refresh_work_derived(c, wid); db.reindex(c, wid)
            audit(request, 'detach-file', f'work:{wid}', str(fid))
            msg = 'File detached; it is now listed under Settings › Unlinked files'
        elif action == 'attach':
            path = files.library_file(f.get('path'))
            fr = con.execute('SELECT * FROM files WHERE path=?', (path,)).fetchone()
            if not (may_take_file(request, fr) if fr else sees_all(request) or not files.private(path)):
                raise ValueError('that file cannot be attached with your account')
            if not fr:
                fr_id = jobs.add_file_row(path)
                fr = con.execute('SELECT * FROM files WHERE id=?', (fr_id,)).fetchone()
            role = f.get('role') if f.get('role') in ('primary', 'alternative', 'part', 'ancillary') else 'alternative'
            with db.tx() as c:
                main = reading.main_file(c, wid)
                c.execute('DELETE FROM work_files WHERE file_id=?', (fr['id'],))
                if role == 'primary':
                    c.execute("UPDATE work_files SET role='alternative' WHERE work_id=? AND role='primary'", (wid,))
                c.execute('INSERT INTO work_files(work_id,file_id,role) VALUES (?,?,?)', (wid, fr['id'], role))
                reading.main_changed(c, wid, main)
                files.fill_source(c, wid)
                db.refresh_work_derived(c, wid); db.reindex(c, wid)
            audit(request, 'attach-file', f'work:{wid}', path)
            msg = 'File attached'
            if f.get('rename'):
                done, problems = tools.rename_to_standard(wid, {fr['id']})
                for a, b in done:
                    audit(request, 'rename-file', f'work:{wid}', {'from': a, 'to': b})
                msg += ' and renamed to the standard name' if done else (' (not renamed: ' + '; '.join(problems) + ')' if problems else '')
    except (OSError, ValueError, PermissionError) as e:
        log.warning('file action %s on work %s failed: %s', action, wid, e)
        msg = f'Failed: {e}'
    bust_nav()
    return RedirectResponse(f'/w/{wid}?edit=1&msg=' + quote(msg) + ('&err=1' if msg.startswith('Failed') or 'not renamed' in msg else ''), 303)


@app.post('/w/{wid}/main')
def record_main(request: Request, wid: int, file_id: int = Form(...)):
    """Make another file of the record its main file (the arrow in the file list)."""
    need(request, 'files')
    need_edit(request, wid)
    with db.tx() as c:
        f = c.execute('SELECT f.path FROM work_files wf JOIN files f ON f.id=wf.file_id WHERE wf.work_id=? AND wf.file_id=?', (wid, file_id)).fetchone()
        if not f:
            raise HTTPException(404, 'Not found')
        main = reading.main_file(c, wid)
        c.execute("UPDATE work_files SET role='alternative' WHERE work_id=? AND role='primary' AND file_id<>?", (wid, file_id))
        c.execute("UPDATE work_files SET role='primary' WHERE work_id=? AND file_id=?", (wid, file_id))
        reading.main_changed(c, wid, main)
        db.refresh_work_derived(c, wid); db.reindex(c, wid)
    audit(request, 'main-file', f'work:{wid}', f['path'])
    bust_nav()
    return RedirectResponse(f'/w/{wid}?msg=' + quote('Main file changed'), 303)


@app.post('/w/{wid}/delete')
async def record_delete(request: Request, wid: int):
    need(request, 'delete')
    w = need_edit(request, wid)
    if w['visibility'] == 'pending':
        return RedirectResponse('/settings/imports?msg=' + quote('Reject imports from this page'), 303)
    f = await request.form()
    n = jobs.delete_works([wid], with_files=bool(f.get('with_files')), user=request.state.user['username'])
    audit(request, 'delete', f'work:{wid}', f'with_files={bool(f.get("with_files"))}; {n} file(s) to BIN')
    bust_nav()
    return RedirectResponse('/all?msg=' + quote('Record deleted'), 303)


@app.post('/new')
async def record_new(request: Request):
    need(request, 's_create')
    f = await request.form()
    title = (f.get('title') or 'Untitled').strip()
    with db.tx() as c:
        wid = c.execute('''INSERT INTO works(citekey,type,title,authors,form,visibility,needs_review,date_added,updated_at)
                           VALUES (?,?,?,?,?,?,1,?,?)''', (f'new{int(time.time() * 1000)}', f.get('type') or 'book', title, '[]',
                                                           'non-fiction', 'public', auth.now(), auth.now())).lastrowid
        fid = search.to_int(f.get('file_id'))
        fr = fid and c.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
        if fr and can(request, 'files') and may_take_file(request, fr):
            c.execute('DELETE FROM work_files WHERE file_id=?', (fid,))
            c.execute("INSERT INTO work_files(work_id,file_id,role) VALUES (?,?,'primary')", (wid, fid))
            fr = c.execute('SELECT date_added FROM files WHERE id=?', (fid,)).fetchone()
            if fr and fr[0]:
                c.execute('UPDATE works SET date_added=? WHERE id=?', (fr[0], wid))
            files.fill_source(c, wid)
        db.refresh_work_derived(c, wid); db.reindex(c, wid)
    audit(request, 'create', f'work:{wid}', title)
    bust_nav()
    return RedirectResponse(f'/w/{wid}?edit=1', 303)


# ---------------------------------------------------------------- files, covers, readers
def _disposition(kind, name):
    return f"{kind}; filename*=UTF-8''{quote(name)}"


@app.get('/f/{fid}')
def serve_file(request: Request, fid: int, dl: int = 0, view: int = 0):
    f = get_file(request, fid)
    shared = is_shared(request)
    if dl or shared or (f['filetype'] or '').lower() not in config.VIEWABLE:
        need(request, 'download')
    try:
        p = files.abs_path(f['path'])
    except PermissionError:
        raise HTTPException(404, 'Not found')
    if not p.exists() or not p.is_file():
        raise HTTPException(404, 'File not found on disk')
    if shared:      # always a whole file as a download, and every one counts: no viewing, no parts, no copy kept by the browser
        if not auth.take_download(request.state.user):
            return tpl.TemplateResponse(request, 'error.html', ctx(request, code=429, message='O limite de dez downloads por dia foi atingido. Renova-se à meia-noite.'), status_code=429)
        request.scope['headers'] = [h for h in request.scope['headers'] if h[0] not in (b'range', b'if-range')]
        return _file_response(p, f, 1, {'Cache-Control': 'private, no-store', 'Accept-Ranges': 'none'})
    if view and not dl and f['filetype'] in ('html', 'htm', 'txt') and p.stat().st_size < 30_000_000:
        return serve_html(request, p, fid, f['filetype'] == 'txt')
    return _file_response(p, f, dl)


# A saved page may fetch its styles, images, fonts and media from the web (https only), and nothing else: no scripts,
# forms or frames, no access to this site or its cookies. Links open in a new tab. The one script that runs is ours,
# named by a random value in each response: it tells the reader how far down the page is (files.SCROLL_JS).
HTML_VIEW_CSP = ("sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; default-src 'none'; script-src 'nonce-{nonce}'; img-src https: data:; "
                 "style-src https: data: 'unsafe-inline'; font-src https: data:; media-src https: data:; "
                 "form-action 'none'; frame-ancestors 'self'; upgrade-insecure-requests")


def serve_html(request, p, fid, plain=False):
    row = db.get().execute("SELECT w.url FROM works w JOIN work_files wf ON wf.work_id=w.id WHERE wf.file_id=? AND wf.role='primary'", (fid,)).fetchone()
    proto = request.headers.get('x-forwarded-proto', '').split(',')[0].strip()
    own = f"{proto if proto in ('http', 'https') else request.url.scheme}://{request.headers.get('host', '')}/f/{fid}?view=1"
    nonce = secrets.token_urlsafe(18)
    body = files.text_view(p, nonce) if plain else files.html_view(p, (row['url'] if row else '') or files.html_source(p), own, nonce)
    return Response(body, media_type='text/html; charset=utf-8', headers={
        'Content-Security-Policy': HTML_VIEW_CSP.format(nonce=nonce), 'Referrer-Policy': 'no-referrer', 'Cache-Control': 'private, no-cache'})


def _file_response(p, f, dl, extra=None):
    mt = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
    ft = (f['filetype'] or '').lower()
    headers = {'Content-Disposition': _disposition('attachment' if dl else 'inline', p.name), **(extra or {})}
    if ft in ('html', 'htm', 'txt', 'svg', 'xml') or mt in ('text/html', 'image/svg+xml'):
        headers['Content-Security-Policy'] = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
        if mt == 'text/html' and not dl:
            mt = 'text/html'
    elif ft == 'pdf':
        headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'self'"
    if mt.startswith('text/') and 'charset' not in mt:
        mt += '; charset=utf-8'
    return FileResponse(p, media_type=mt, headers=headers)


# ---------------------------------------------------------------- share links (public, one file each)
# A user with the permission makes a link for one file of a public record. The link works without signing in until it
# expires or is revoked. Only a hash of the token is stored; the link is shown once, when it is made.
def share_days():
    return max(1, min(365, search.to_int(db.setting('share_days', '30')) or 30))


@app.post('/share')
def share_create(request: Request, file_id: int = Form(...)):
    need(request, 'share')
    con = db.get()
    row = con.execute('''SELECT w.id wid, f.path FROM work_files wf JOIN works w ON w.id=wf.work_id JOIN files f ON f.id=wf.file_id
                         WHERE wf.file_id=? AND w.visibility='public' AND f.missing=0 ORDER BY wf.role='primary' DESC''', (file_id,)).fetchone()
    if not row:
        raise HTTPException(400, 'Only files of public records can be shared')
    token = secrets.token_urlsafe(32)
    days = share_days()
    exp = (datetime.now(timezone.utc) + timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')
    with db.tx() as c:
        c.execute('INSERT INTO shares(token_hash,file_id,work_id,created_by,created_at,expires_at) VALUES (?,?,?,?,?,?)',
                  (auth._h(token), file_id, row['wid'], request.state.user['username'], auth.now(), exp))
    audit(request, 'share-create', f"work:{row['wid']}", f"file {file_id} · {row['path']} · {days} days")
    path = f'/s/{token}'
    if 'application/json' in request.headers.get('accept', ''):
        return JSONResponse({'path': path, 'expires': exp[:10], 'days': days})
    return RedirectResponse(f"/w/{row['wid']}?msg=" + quote(f'Share link (shown only now, valid {days} days): {str(request.base_url).rstrip("/")}{path}'), 303)


@app.get('/s/{token}')
def share_get(request: Request, token: str):
    con = db.get()
    sh = con.execute('SELECT * FROM shares WHERE token_hash=?', (auth._h(token),)).fetchone()
    f = None
    if sh and not sh['revoked'] and sh['expires_at'] > auth.now():
        f = con.execute('''SELECT f.* FROM files f JOIN work_files wf ON wf.file_id=f.id JOIN works w ON w.id=wf.work_id
                           WHERE f.id=? AND w.visibility='public' AND f.missing=0''', (sh['file_id'],)).fetchone()
    p = None
    if f:
        try:
            p = files.abs_path(f['path'])
        except PermissionError:
            p = None
    if not p or not p.is_file():
        return HTMLResponse('<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex">'
                            '<title>Link not available</title><p style="font:16px system-ui;margin:3em">'
                            'This link has expired or is no longer available.</p>', 410,
                            headers={'X-Robots-Tag': 'noindex, nofollow', 'Referrer-Policy': 'no-referrer'})
    with db.tx() as c:
        c.execute('UPDATE shares SET downloads=downloads+1, last_at=? WHERE id=?', (auth.now(), sh['id']))
        c.execute('INSERT INTO audit(at,user,action,target,detail) VALUES (?,?,?,?,?)',
                  (auth.now(), '(share link)', 'share-download', f"work:{sh['work_id']}", f"share {sh['id']} · {auth.client_ip(request)}"))
    return _file_response(p, f, 1, {'X-Robots-Tag': 'noindex, nofollow', 'Referrer-Policy': 'no-referrer',
                                    'Cache-Control': 'private, no-store',
                                    'Content-Security-Policy': "sandbox; default-src 'none'"})


PLACEHOLDER = None


@app.get('/cover/{fid}')
def cover(request: Request, fid: int):
    f = get_file(request, fid)
    out = config.COVERS_DIR / f'{fid}.webp'
    none = config.COVERS_DIR / f'{fid}.none'
    if not out.exists() and not none.exists():
        if not files.make_cover(f):
            none.touch()
        jobs.trim()
    if out.exists():
        return FileResponse(out, media_type='image/webp')
    return Response(status_code=204)


@app.get('/cover/r/{wid}')
def own_cover(request: Request, wid: int):
    """The cover image uploaded for a record."""
    w = get_work(request, wid)
    p = files.own_cover(w['cover']) if w['cover'] else None
    return FileResponse(p, media_type='image/webp') if p and p.exists() else Response(status_code=204)


@app.post('/w/{wid}/cover')
async def cover_upload(request: Request, wid: int):
    """Set the record's own cover (the body is the image), or go back to the file's cover (empty body). Saved at once."""
    old = need_edit(request, wid)['cover']
    data = bytearray()
    async for block in request.stream():
        data += block
        if len(data) > 20 * 1024 * 1024:
            return JSONResponse({'error': 'Use an image under 20 MB'}, 413)
    name = None
    if data:
        try:
            name = await run_in_threadpool(files.save_own_cover, bytes(data))
        except ValueError as e:
            return JSONResponse({'error': str(e)}, 400)
    with db.tx() as c:
        c.execute('UPDATE works SET cover=? WHERE id=?', (name, wid))
    files.drop_own_cover(old)
    audit(request, 'cover', f'work:{wid}', 'uploaded' if name else 'removed')
    jobs.trim()
    return JSONResponse({'src': f'/cover/r/{wid}?v={name}' if name else None})


@app.get('/read/{fid}', response_class=HTMLResponse)
def reader(request: Request, fid: int):
    no_shared(request)
    f = get_file(request, fid)
    w = db.get().execute('''SELECT w.* FROM works w JOIN work_files wf ON wf.work_id=w.id WHERE wf.file_id=?''', (fid,)).fetchone()
    kind = config.VIEWABLE.get((f['filetype'] or '').lower())
    if not kind:
        return RedirectResponse(f'/f/{fid}?dl=1', 303)
    if w:                       # for "Read" in the authors list
        with db.tx() as c:
            c.execute('INSERT INTO reads(user_id,work_id,at) VALUES (?,?,?) ON CONFLICT(user_id,work_id) DO UPDATE SET at=excluded.at',
                      (request.state.user['id'], w['id'], auth.now()))
    resp = tpl.TemplateResponse(request, 'reader.html', ctx(request, f=f, w=w, kind=kind, pos=reading.of_file(reader_of(request), fid)))
    if kind == 'pdf':
        resp.headers['Content-Security-Policy'] = CSP_PDF
    return resp


@app.get('/comic/{fid}/pages')
def comic_pages(request: Request, fid: int):
    no_shared(request)
    f = get_file(request, fid)
    try:
        names = files.archive_list(files.abs_path(f['path']))
    except Exception as e:
        log.warning('comic list %s: %s', fid, e)
        raise HTTPException(500, 'Could not open archive')
    return {'pages': len(names)}


@app.get('/comic/{fid}/p/{n}')
def comic_page(request: Request, fid: int, n: int):
    no_shared(request)
    f = get_file(request, fid)
    p = files.abs_path(f['path'])
    names = files.archive_list(p)
    if not 0 <= n < len(names):
        raise HTTPException(404, 'No such page')
    data = files.archive_member(p, names[n])
    mt = mimetypes.guess_type(names[n])[0] or 'image/jpeg'
    return Response(data, media_type=mt, headers={'Cache-Control': 'private, max-age=86400'})


# ---------------------------------------------------------------- CSV export
WORK_COLS = ['id', 'citekey', 'form', 'type', 'title', 'subtitle', 'authors', 'editors_only', 'year', 'edition', 'volume',
             'publisher', 'container', 'doi', 'isbn', 'url', 'language', 'area', 'series', 'series_index', 'themes', 'tags', 'keywords',
             'visibility', 'needs_review', 'date_added', 'primary_filetype', 'filetypes', 'primary_file', 'summary', 'notes']


def works_csv_rows(ids=None, admin=True):
    con = db.get()
    where = "WHERE w.visibility<>'pending'" if admin else "WHERE w.visibility='public'"
    if ids is not None:
        where = (where + (' AND ' if where else 'WHERE ')) + f"w.id IN ({','.join(str(int(i)) for i in ids) or '0'})"
    for w in con.execute(f'''SELECT w.*, s.name series,
            (SELECT group_concat(t.name, '; ') FROM work_tags wt JOIN tags t ON t.id=wt.tag_id WHERE wt.work_id=w.id) tagnames,
            (SELECT f.path FROM work_files wf JOIN files f ON f.id=wf.file_id WHERE wf.work_id=w.id AND wf.role='primary') pfile
            FROM works w LEFT JOIN series s ON s.id=w.series_id {where} ORDER BY w.title COLLATE NOCASE'''):
        yield [w['id'], w['citekey'], w['form'], w['type'], w['title'], w['subtitle'], '; '.join(jl(w['authors'])), w['editors_only'],
               w['year'], w['edition'], w['volume'], w['publisher'], w['container'], w['doi'], w['isbn'], w['url'], w['language'], w['area'],
               w['series'], w['series_index'], '; '.join(jl(w['themes'])), w['tagnames'] or '', '; '.join(jl(w['keywords'])),
               w['visibility'], w['needs_review'], w['date_added'], w['primary_filetype'], '; '.join(jl(w['filetypes'])),
               w['pfile'], w['summary'], w['notes']]


PRIVATE_COLS = ('citekey', 'date_added', 'notes', 'visibility', 'needs_review')


def reader_cols(request, header, rows):
    """The CSV leaves out what the user does not see on a record."""
    drop = (() if sees_all(request) else PRIVATE_COLS) + (() if can(request, 'filenames') else ('primary_file',))
    keep = [i for i, c in enumerate(header) if c not in drop]
    return [header[i] for i in keep], ([r[i] for i in keep] for r in rows)


def csv_response(header, rows, name):
    buf = io.StringIO()
    wr = csv.writer(buf)
    wr.writerow(header)
    wr.writerows(rows)
    return Response('﻿' + buf.getvalue(), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': _disposition('attachment', name)})


@app.get('/export/works.csv')
def export_works(request: Request):
    need(request, 'export')
    return csv_response(*reader_cols(request, WORK_COLS, works_csv_rows(admin=sees_all(request))), 'works.csv')


@app.get('/export/results.csv')
def export_results(request: Request):
    need(request, 'export')
    p = params_of(request)
    return csv_response(*reader_cols(request, WORK_COLS, works_csv_rows(search.ids(p, sees_all(request)), admin=sees_all(request))), 'search-results.csv')


@app.get('/export/files.csv')
def export_files(request: Request):
    need(request, 's_export')
    return csv_response(*jobs.files_csv(public=not sees_all(request)), 'files.csv')


# ---------------------------------------------------------------- account (any user)
@app.get('/account', response_class=HTMLResponse)
def account(request: Request, msg: str = ''):
    return tpl.TemplateResponse(request, 'account.html', ctx(request, msg=msg, left=auth.downloads_left(request.state.user) if is_shared(request) else None, per_day=auth.DAILY_DOWNLOADS, profile=access.profile_of(request.state.user)['name']))


@app.post('/account/colour')
def account_colour(request: Request, highlight: str = Form(''), reset: str = Form('')):
    no_shared(request)
    colour = None if reset else palette.valid(highlight)
    if not reset and not colour:
        return RedirectResponse('/account?err=1&msg=' + quote('The highlight colour must be a code like ' + palette.DEFAULT), 303)
    with db.tx() as c:
        c.execute('UPDATE users SET highlight=? WHERE id=?', (colour, request.state.user['id']))
    return RedirectResponse('/account?msg=' + quote('Back to the default colours' if reset else 'Highlight colour saved'), 303)


@app.post('/account')
def account_post(request: Request, current: str = Form(''), new: str = Form(''), new2: str = Form('')):
    no_shared(request)
    u = request.state.user
    try:
        auth.ph.verify(u['pw_hash'], current)
    except Exception:
        return RedirectResponse('/account?err=1&msg=' + quote('Current password is wrong'), 303)
    if new != new2:
        return RedirectResponse('/account?err=1&msg=' + quote('The new passwords do not match'), 303)
    try:
        auth.set_password(u['id'], new)
    except ValueError as e:
        return RedirectResponse('/account?err=1&msg=' + quote(str(e)), 303)
    auth.end_sessions(u['id'], keep_token=request.cookies.get(auth.COOKIE))
    audit(request, 'password', f"user:{u['id']}", 'changed own password')
    return RedirectResponse('/account?msg=' + quote('Password changed. Other sessions were signed out.'), 303)


@app.get('/add')
def add_files(request: Request):
    """Where contributors sent files before they had the settings."""
    need(request, 's_upload')
    return RedirectResponse('/settings/catalog', 303)


# ---------------------------------------------------------------- settings (each page by its permission)
from . import settings_routes  # noqa: E402  (registers /settings/* routes)
settings_routes.register(app, tpl, ctx, can, need, need_admin, audit, bust_nav)
