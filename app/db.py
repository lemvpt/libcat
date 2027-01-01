"""SQLite access, schema and search index. One database file in DATA_DIR."""
import json, re, sqlite3, threading
from contextlib import contextmanager
from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS works (
  id INTEGER PRIMARY KEY, citekey TEXT UNIQUE, type TEXT, title TEXT, subtitle TEXT, authors TEXT DEFAULT '[]',
  editors_only INTEGER DEFAULT 0, year INTEGER, edition TEXT, volume TEXT, publisher TEXT, container TEXT,
  doi TEXT, isbn TEXT, language TEXT, area TEXT, keywords TEXT DEFAULT '[]', visibility TEXT DEFAULT 'public',
  confidence REAL, notes TEXT, needs_review INTEGER DEFAULT 0, date_added TEXT, collections TEXT DEFAULT '[]',
  old_paths TEXT DEFAULT '[]', form TEXT DEFAULT 'non-fiction', series_id INTEGER, series_index TEXT,
  themes TEXT DEFAULT '[]', primary_filetype TEXT, filetypes TEXT DEFAULT '[]', updated_at TEXT);
CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY, path TEXT UNIQUE, name TEXT, ext TEXT, filetype TEXT, kind TEXT, size INTEGER,
  pages INTEGER, has_text INTEGER, sha256 TEXT, date_added TEXT, modified_at TEXT, orig_path TEXT,
  missing INTEGER DEFAULT 0, in_bundle INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS work_files (work_id INTEGER, file_id INTEGER, role TEXT, note TEXT,
  PRIMARY KEY (work_id, file_id));
CREATE TABLE IF NOT EXISTS file_text (file_id INTEGER PRIMARY KEY, text TEXT);
CREATE TABLE IF NOT EXISTS profiles (key TEXT PRIMARY KEY, name TEXT, perms TEXT);
CREATE TABLE IF NOT EXISTS series (id INTEGER PRIMARY KEY, name TEXT UNIQUE, kind TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS themes (id TEXT PRIMARY KEY, label TEXT, form TEXT, keywords TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS work_themes (work_id INTEGER, theme_id TEXT, score INTEGER, source TEXT,
  PRIMARY KEY (work_id, theme_id));
CREATE TABLE IF NOT EXISTS tags (id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS work_tags (work_id INTEGER, tag_id INTEGER, PRIMARY KEY (work_id, tag_id));
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE, pw_hash TEXT,
  role TEXT DEFAULT 'reader', created_at TEXT, last_login TEXT, disabled INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER, csrf TEXT,
  created_at TEXT, expires_at TEXT, ip TEXT, ua TEXT);
CREATE TABLE IF NOT EXISTS login_attempts (id INTEGER PRIMARY KEY, username TEXT, ip TEXT, at TEXT, ok INTEGER);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, at TEXT, user TEXT, action TEXT, target TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS app_log (id INTEGER PRIMARY KEY, at TEXT, level TEXT, source TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS removed_files (id INTEGER PRIMARY KEY, path TEXT, name TEXT, top_folder TEXT,
  sha256 TEXT, size INTEGER, date_added TEXT, kept_path TEXT, reason TEXT, moved_to TEXT, removed_at TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS imports (id INTEGER PRIMARY KEY, work_id INTEGER, file_id INTEGER, source TEXT, state TEXT,
  orig_name TEXT, created_by TEXT, created_at TEXT, finished_at TEXT, confidence REAL, warnings TEXT DEFAULT '[]',
  details TEXT DEFAULT '{}', message TEXT);
CREATE TABLE IF NOT EXISTS http_cache (url TEXT PRIMARY KEY, status INTEGER, body TEXT, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS shares (id INTEGER PRIMARY KEY, token_hash TEXT UNIQUE, file_id INTEGER, work_id INTEGER,
  created_by TEXT, created_at TEXT, expires_at TEXT, revoked INTEGER DEFAULT 0, downloads INTEGER DEFAULT 0, last_at TEXT);
CREATE TABLE IF NOT EXISTS reads (user_id INTEGER, work_id INTEGER, at TEXT, PRIMARY KEY (user_id, work_id));
CREATE TRIGGER IF NOT EXISTS reads_work AFTER DELETE ON works BEGIN DELETE FROM reads WHERE work_id=old.id; END;
CREATE TRIGGER IF NOT EXISTS reads_user AFTER DELETE ON users BEGIN DELETE FROM reads WHERE user_id=old.id; END;
CREATE TABLE IF NOT EXISTS downloads (id INTEGER PRIMARY KEY, user_id INTEGER, day TEXT);
CREATE TRIGGER IF NOT EXISTS downloads_user AFTER DELETE ON users BEGIN DELETE FROM downloads WHERE user_id=old.id; END;
CREATE INDEX IF NOT EXISTS reads_by_work ON reads(work_id);
CREATE INDEX IF NOT EXISTS works_year ON works(year);
CREATE INDEX IF NOT EXISTS works_added ON works(date_added);
CREATE INDEX IF NOT EXISTS works_form ON works(form);
CREATE INDEX IF NOT EXISTS works_ft ON works(primary_filetype);
CREATE INDEX IF NOT EXISTS works_series ON works(series_id);
CREATE INDEX IF NOT EXISTS wf_file ON work_files(file_id);
CREATE INDEX IF NOT EXISTS wt_theme ON work_themes(theme_id);
CREATE INDEX IF NOT EXISTS wtag_tag ON work_tags(tag_id);
CREATE INDEX IF NOT EXISTS files_ft ON files(filetype);
CREATE VIRTUAL TABLE IF NOT EXISTS works_fts USING fts5(title, people, meta, body,
  tokenize='unicode61 remove_diacritics 2');
"""

_local = threading.local()


def connect():
    con = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=OFF')
    con.execute('PRAGMA busy_timeout=30000')
    con.execute('PRAGMA cache_size=-1024')      # 1 MB page cache per connection (one per worker thread)
    return con


def get():
    """One connection per worker thread."""
    con = getattr(_local, 'con', None)
    if con is None:
        con = _local.con = connect()
    return con


@contextmanager
def tx():
    con = get()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise


def init():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.COVERS_DIR.mkdir(parents=True, exist_ok=True)
    config.OWN_COVERS_DIR.mkdir(parents=True, exist_ok=True)
    config.CSV_DIR.mkdir(parents=True, exist_ok=True)
    config.STAGING_DIR.mkdir(parents=True, exist_ok=True)
    config.TMP_DIR.mkdir(parents=True, exist_ok=True)
    con = connect()
    con.executescript(SCHEMA)
    from . import reading
    con.executescript(reading.SCHEMA)
    # columns added after first release
    for table, col, decl in [('works', 'updated_at', 'TEXT'), ('files', 'missing', 'INTEGER DEFAULT 0'),
                              ('users', 'kind', "TEXT DEFAULT ''"), ('works', 'vis_after', 'TEXT'), ('users', 'highlight', 'TEXT'),
                              ('users', 'access', 'TEXT'), ('sessions', 'welcomed', 'INTEGER DEFAULT 0'),
                              ('works', 'url', 'TEXT'), ('works', 'summary', 'TEXT'), ('works', 'cover', 'TEXT')]:
        cols = {r[1] for r in con.execute(f'PRAGMA table_info({table})')}
        if col not in cols:
            con.execute(f'ALTER TABLE {table} ADD COLUMN {col} {decl}')
            if col == 'highlight':      # accounts made before the colour was a user setting keep the colour they had
                con.execute("UPDATE users SET highlight=coalesce((SELECT value FROM settings WHERE key='highlight'), '#00a8f0')")
                con.execute("DELETE FROM settings WHERE key='highlight'")
            if col == 'url':            # source addresses were kept as a last line in the notes before they had a field
                for wid, notes in con.execute("SELECT id, notes FROM works WHERE notes LIKE '%Source: http%'").fetchall():
                    m = re.search(r'(?:^|\n)Source: (https?://\S+)\s*$', notes)
                    if m:
                        con.execute('UPDATE works SET url=?, notes=? WHERE id=?', (m.group(1), notes[:m.start()].strip(), wid))
    # entries without a path point to no file (the attach form once accepted an empty path)
    for (fid,) in con.execute("SELECT id FROM files WHERE trim(coalesce(path,''))=''").fetchall():
        wids = [r[0] for r in con.execute('SELECT work_id FROM work_files WHERE file_id=?', (fid,))]
        for table, col in (('work_files', 'file_id'), ('file_text', 'file_id'), ('files', 'id')):
            con.execute(f'DELETE FROM {table} WHERE {col}=?', (fid,))
        for wid in wids:
            refresh_work_derived(con, wid); reindex(con, wid)
    con.commit()
    if con.execute('SELECT count(*) FROM works').fetchone()[0] and \
            not con.execute('SELECT count(*) FROM works_fts').fetchone()[0]:
        reindex_all(con)
    con.close()


def jl(s):
    try:
        v = json.loads(s or '[]')
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def fts_row(con, wid):
    w = con.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone()
    if not w:
        return None
    people = ' '.join(jl(w['authors']))
    tags = [r[0] for r in con.execute('SELECT t.name FROM tags t JOIN work_tags wt ON wt.tag_id=t.id WHERE wt.work_id=?', (wid,))]
    s = con.execute('SELECT name FROM series WHERE id=?', (w['series_id'],)).fetchone() if w['series_id'] else None
    meta = ' '.join(filter(None, [w['subtitle'], w['publisher'], w['container'], w['doi'], w['isbn'], w['url'],
                                  ' '.join(jl(w['keywords'])), ' '.join(tags), s[0] if s else '', w['summary'], w['notes'],
                                  str(w['year'] or '')]))
    body = ' '.join(r[0] or '' for r in con.execute(
        '''SELECT ft.text FROM file_text ft JOIN work_files wf ON wf.file_id=ft.file_id
           WHERE wf.work_id=? AND wf.role IN ('primary','alternative')''', (wid,)))
    # also index file names, so searching by an old or current filename works
    names = ' '.join(r[0] for r in con.execute(
        'SELECT f.path FROM files f JOIN work_files wf ON wf.file_id=f.id WHERE wf.work_id=?', (wid,)))
    return (w['title'] or '', people, meta + ' ' + names + ' ' + ' '.join(jl(w['old_paths'])), body[:60000])


def reindex(con, wid):
    con.execute('DELETE FROM works_fts WHERE rowid=?', (wid,))
    r = fts_row(con, wid)
    if r:
        con.execute('INSERT INTO works_fts(rowid,title,people,meta,body) VALUES (?,?,?,?,?)', (wid, *r))


def reindex_all(con):
    con.execute('DELETE FROM works_fts')
    for (wid,) in con.execute('SELECT id FROM works').fetchall():
        reindex(con, wid)
    con.commit()


def refresh_work_derived(con, wid):
    """Keep the denormalised columns (themes JSON, filetypes) in step with the link tables."""
    th = [r[0] for r in con.execute('SELECT theme_id FROM work_themes WHERE work_id=? ORDER BY score DESC', (wid,))]
    fts = con.execute('''SELECT f.filetype, wf.role FROM work_files wf JOIN files f ON f.id=wf.file_id
                         WHERE wf.work_id=? ORDER BY wf.role='primary' DESC''', (wid,)).fetchall()
    primary = next((r[0] for r in fts if r[1] == 'primary'), fts[0][0] if fts else None)
    types = sorted({r[0] for r in fts if r[1] in ('primary', 'alternative') and r[0]})
    con.execute('UPDATE works SET themes=?, primary_filetype=?, filetypes=? WHERE id=?',
                (json.dumps(th), primary, json.dumps(types), wid))


def setting(key, default=None):
    r = get().execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return r[0] if r else default


def set_setting(key, value):
    with tx() as con:
        con.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                    (key, value))
