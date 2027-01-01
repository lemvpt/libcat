"""Background and bulk jobs: library scan, covers, CSV snapshot, theme mapping, deletions, BIN."""
import csv, json, logging, os, re, shutil, subprocess, threading, time, unicodedata
from datetime import datetime, timezone
from pathlib import Path
from . import config, db, files

log = logging.getLogger('ler.jobs')
STATE = {}          # job name -> dict(running, started, finished, message, progress)
_lock = threading.Lock()
SKIP_DIRS = {'.sync', '.hist', '.git', '.Trash', '@eaDir', '#recycle'}
KIND = {'pdf': 'pdf', 'epub': 'epub', 'mobi': 'ebook', 'azw': 'ebook', 'azw3': 'ebook', 'fb2': 'ebook', 'djvu': 'djvu',
        'cbr': 'comic', 'cbz': 'comic', 'mp3': 'audio', 'm4a': 'audio', 'm4b': 'audio', 'jpg': 'image', 'jpeg': 'image',
        'png': 'image', 'gif': 'image', 'tif': 'image', 'tiff': 'image', 'doc': 'office', 'docx': 'office', 'ppt': 'office',
        'pptx': 'office', 'odt': 'office', 'rtf': 'office', 'txt': 'text', 'html': 'text', 'htm': 'text'}
ALIAS = {'jpeg': 'jpg', 'tif': 'tiff', 'htm': 'html'}


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def trim():
    """Give freed memory back to the system after heavy work (covers, scans). glibc only; no-op elsewhere."""
    import ctypes, ctypes.util, gc
    gc.collect()
    try:
        ctypes.CDLL(ctypes.util.find_library('c') or 'libc.so.6').malloc_trim(0)
    except (OSError, AttributeError):
        pass


def start(name, fn, *args):
    """Run fn in a thread unless that job is already running."""
    with _lock:
        if STATE.get(name, {}).get('running'):
            return False
        STATE[name] = dict(running=True, started=now(), finished=None, message='started', progress='')

    def run():
        try:
            msg = fn(*args)
            STATE[name].update(message=msg or 'done')
        except Exception as e:
            log.exception('job %s failed', name)
            STATE[name].update(message=f'failed: {e}')
        finally:
            STATE[name].update(running=False, finished=now())
            trim()
    threading.Thread(target=run, daemon=True).start()
    return True


# ---------------------------------------------------------------- CSV snapshot in DATA_DIR/csv (debounced)
_csv_timer = None


def schedule_csv(delay=5):
    global _csv_timer
    if _csv_timer:
        _csv_timer.cancel()
    _csv_timer = threading.Timer(delay, write_csv)
    _csv_timer.daemon = True
    _csv_timer.start()


def files_csv(public=False):
    """Every file (header, rows); public: only those of public records."""
    con = db.connect()
    header = ['id', 'work_id', 'work_citekey', 'role', 'path', 'filetype', 'size', 'pages', 'has_text', 'sha256', 'date_added', 'missing']
    rows = [list(r) for r in con.execute('''SELECT f.id, wf.work_id, w.citekey, wf.role, f.path, f.filetype, f.size, f.pages, f.has_text,
        f.sha256, f.date_added, f.missing FROM files f LEFT JOIN work_files wf ON wf.file_id=f.id LEFT JOIN works w ON w.id=wf.work_id
        WHERE coalesce(w.visibility,'') <> 'pending' AND f.path NOT LIKE '@staging/%'
        ''' + ("AND w.visibility='public' " if public else '') + 'ORDER BY f.path')]
    if public:      # the cite key is for administrators, as in works.csv
        i = header.index('work_citekey')
        header, rows = header[:i] + header[i + 1:], [r[:i] + r[i + 1:] for r in rows]
    con.close()
    return header, rows


def write_csv():
    from .main import WORK_COLS, works_csv_rows
    try:
        tmp = config.CSV_DIR / 'works.csv.tmp'
        with open(tmp, 'w', newline='', encoding='utf-8') as fh:
            w = csv.writer(fh); w.writerow(WORK_COLS); w.writerows(works_csv_rows(admin=True))
        tmp.replace(config.CSV_DIR / 'works.csv')
        h, rows = files_csv()
        tmp = config.CSV_DIR / 'files.csv.tmp'
        with open(tmp, 'w', newline='', encoding='utf-8') as fh:
            w = csv.writer(fh); w.writerow(h); w.writerows(rows)
        tmp.replace(config.CSV_DIR / 'files.csv')
    except Exception:
        log.exception('CSV snapshot failed')


# ---------------------------------------------------------------- adding files
def file_text(p, ft):
    """First pages of text, for search (PDF only; cheap)."""
    if ft != 'pdf':
        return ''
    try:
        r = subprocess.run(['pdftotext', '-l', '4', '-q', str(p), '-'], capture_output=True, timeout=60)
        return r.stdout.decode('utf-8', 'replace')[:20000]
    except Exception:
        return ''


def add_file_row(rel, con=None):
    own = con is None
    con = con or db.connect()
    p = files.abs_path(rel)
    st = p.stat()
    ext = p.suffix.lstrip('.').lower()
    ft = ALIAS.get(ext, ext or 'none')
    added = datetime.fromtimestamp(min(st.st_mtime, getattr(st, 'st_birthtime', st.st_mtime))).strftime('%Y-%m-%dT%H:%M:%S')
    pages = None
    if ft == 'pdf':
        try:
            out = subprocess.run(['pdfinfo', str(p)], capture_output=True, timeout=30).stdout.decode('utf-8', 'replace')
            m = re.search(r'^Pages:\s+(\d+)', out, re.M)
            pages = int(m.group(1)) if m else None
        except Exception:
            pass
    text = file_text(p, ft)
    cur = con.execute('''INSERT INTO files(path,name,ext,filetype,kind,size,pages,has_text,date_added,modified_at,orig_path,missing)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,0)''',
                      (rel, p.name, ext, ft, KIND.get(ext, 'other'), st.st_size, pages, int(len(re.findall(r'[A-Za-zÀ-ÿ]', text)) > 300),
                       added, datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%dT%H:%M:%S'), rel))
    fid = cur.lastrowid
    if text:
        con.execute('INSERT OR REPLACE INTO file_text(file_id,text) VALUES (?,?)', (fid, text))
    if own:
        con.commit(); con.close()
    return fid


# ---------------------------------------------------------------- library scan
def scan():
    """Compare the library on disk with the catalog: add new files (unlinked), flag missing ones,
    and follow files that were moved or renamed outside the app (same name and size, or same size and folder)."""
    root = config.LIBRARY_ROOT
    con = db.connect()
    # files waiting to be imported (uploads and the import folder) are handled by the importer, not the scan
    known = {r['path']: r for r in con.execute('SELECT id, path, name, size, missing FROM files')
             if not r['path'].startswith((files.STAGE, config.IMPORT_NAME + '/'))}
    on_disk = {}
    for d, dirs, fs in os.walk(root):
        rel_d = os.path.relpath(d, root)
        dirs[:] = [x for x in dirs if not x.startswith('.') and x not in SKIP_DIRS and not (rel_d == '.' and x in (config.BIN_NAME, config.IMPORT_NAME))
                   and not x.endswith(('.pages', '.scriv', '.key', '.numbers'))]
        for name in fs:
            if name.startswith('.') or name in ('Icon\r', 'Thumbs.db', 'desktop.ini'):
                continue
            rel = unicodedata.normalize('NFC', os.path.normpath(os.path.join(rel_d, name)) if rel_d != '.' else name)
            try:
                on_disk[rel] = os.path.getsize(os.path.join(d, name))
            except OSError:
                pass
    STATE['scan']['progress'] = f'{len(on_disk)} files on disk'
    missing = [r for p, r in known.items() if p not in on_disk]
    new = [p for p in on_disk if p not in known]
    moved_ids = set()
    by_name = {}
    for p in new:
        by_name.setdefault((os.path.basename(p), on_disk[p]), []).append(p)
    for r in missing:
        cands = by_name.get((r['name'], r['size'])) or []
        if len(cands) == 1:
            np_ = cands[0]
            con.execute('UPDATE files SET path=?, name=?, missing=0 WHERE id=?', (np_, os.path.basename(np_), r['id']))
            new.remove(np_); by_name[(r['name'], r['size'])] = []
            moved_ids.add(r['id'])
    moved = len(moved_ids)
    still_missing = [r for r in missing if r['id'] not in moved_ids]
    for r in still_missing:
        con.execute('UPDATE files SET missing=1 WHERE id=?', (r['id'],))
    for p in on_disk:
        if p in known and known[p]['missing']:
            con.execute('UPDATE files SET missing=0 WHERE id=?', (known[p]['id'],))
    added = 0
    for i, p in enumerate(sorted(new)):
        try:
            add_file_row(p, con); added += 1
        except Exception as e:
            log.warning('scan: could not add %s: %s', p, e)
        if i % 25 == 0:
            STATE['scan']['progress'] = f'adding new files {i}/{len(new)}'
            con.commit()
    con.commit()
    con.close()
    schedule_csv(1)
    db.set_setting('last_scan', json.dumps(dict(at=now(), new=added, missing=len(still_missing), moved=moved, total=len(on_disk))))
    return f'{len(on_disk)} files on disk: {added} new (see Unlinked files), {moved} moved/renamed outside the app followed, {len(still_missing)} missing'


# ---------------------------------------------------------------- subject folders without numbers
def folder_numbers():
    """Rename numbered subject folders ("03 Design & HCI" -> "Design & HCI") and follow them in the catalog.
    Safe to run again: it finishes a run that was interrupted."""
    root = config.LIBRARY_ROOT
    con = db.connect()
    renamed = merged = 0
    problems = []
    if con.execute("SELECT count(*) FROM imports WHERE state NOT IN ('ready','error','refused')").fetchone()[0]:
        con.close()
        return 'not started: imports are still being worked on'
    for old, name in files.area_folders():
        src, dst = root / old, root / name
        STATE.setdefault('folders', {})['progress'] = name
        if src.is_dir() and not dst.exists():
            os.rename(src, dst); renamed += 1
        elif src.is_dir():               # both exist: move the content over, file by file
            for d, _, fs in os.walk(src):
                for x in fs:
                    if x == '.DS_Store':
                        continue
                    a = Path(d) / x
                    b = dst / a.relative_to(src)
                    if b.exists():
                        problems.append(str(a.relative_to(root))); continue
                    b.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(a, b); merged += 1
            for d, _, _ in os.walk(src, topdown=False):
                files.prune_empty(d)
        if not dst.is_dir():             # nothing by that name (or the disk is not mounted): leave the catalog alone
            continue
        # follow in the catalog: only rows whose file is not at the old place any more
        for table, col, key in (('files', 'path', 'id'), ('removed_files', 'kept_path', 'id')):
            for r in con.execute(f"SELECT {key}, {col} FROM {table} WHERE substr({col},1,?)=?", (len(old) + 1, old + '/')).fetchall():
                if r[1] in problems or files.exists(r[1]):
                    continue
                new = name + r[1][len(old):]
                if table == 'files' and con.execute('SELECT 1 FROM files WHERE path=?', (new,)).fetchone():
                    problems.append(r[1]); continue
                con.execute(f'UPDATE {table} SET {col}=? WHERE {key}=?', (new, r[0]))
        con.commit()
    if renamed or merged:
        con.execute('INSERT INTO audit(at,user,action,target,detail) VALUES (?,?,?,?,?)',
                    (now(), '', 'folder-numbers', '', f'{renamed} folders renamed, {merged} files merged'))
        con.commit()
        STATE['folders']['progress'] = 'updating the search index'
        db.reindex_all(con)
    con.close()
    schedule_csv(1)
    if problems:
        log.warning('folder numbers: left in place because the name is taken: %s', '; '.join(problems[:20]))
    return f'{renamed} folders renamed' + (f', {merged} files merged into existing folders' if merged else '') + \
        (f', {len(problems)} files left in place (see Errors and messages)' if problems else '')


def numbered_folders():
    return [old for old, _ in files.area_folders() if (config.LIBRARY_ROOT / old).is_dir()]


# ---------------------------------------------------------------- source addresses of saved web pages
def sources():
    """Fill the source link of records whose HTML file names its own address. Never overwrites one."""
    con = db.connect()
    rows = con.execute("""SELECT DISTINCT w.id FROM works w JOIN work_files wf ON wf.work_id=w.id
        JOIN files f ON f.id=wf.file_id WHERE f.filetype='html' AND f.missing=0 AND coalesce(w.url,'')=''""").fetchall()
    n = 0
    for r in rows:
        if files.fill_source(con, r['id']):
            con.execute('UPDATE works SET updated_at=? WHERE id=?', (now(), r['id']))
            db.reindex(con, r['id']); con.commit(); n += 1
    con.close()
    schedule_csv(1)
    return f'{n} source links found in {len(rows)} saved web pages without one'


# ---------------------------------------------------------------- covers
def covers():
    con = db.connect()
    rows = con.execute('''SELECT f.* FROM files f JOIN work_files wf ON wf.file_id=f.id WHERE wf.role='primary'
                          AND f.filetype IN ('pdf','epub','cbz','cbr','jpg','png') AND f.missing=0''').fetchall()
    con.close()
    made = failed = 0
    for i, f in enumerate(rows):
        out = config.COVERS_DIR / f"{f['id']}.webp"
        none = config.COVERS_DIR / f"{f['id']}.none"
        if out.exists() or none.exists():
            continue
        if files.make_cover(f):
            made += 1
        else:
            none.touch(); failed += 1
        if i % 10 == 0:
            STATE['covers']['progress'] = f'{i}/{len(rows)}'
    return f'{made} covers made, {failed} not possible, {len(rows)} primary files checked'


def clear_failed_covers():
    n = 0
    for p in config.COVERS_DIR.glob('*.none'):
        p.unlink(); n += 1
    return n


# ---------------------------------------------------------------- themes from keywords
def assign_themes(only_unthemed=True):
    con = db.connect()
    themes = [dict(id=r['id'], form=r['form'], kws=db.jl(r['keywords'])) for r in con.execute('SELECT * FROM themes')]
    q = "SELECT id, form, keywords FROM works WHERE visibility<>'pending'" + (' AND id NOT IN (SELECT work_id FROM work_themes)' if only_unthemed else '')
    n = 0
    for w in con.execute(q).fetchall():
        kws = [k.lower() for k in db.jl(w['keywords'])]
        if not kws:
            continue
        scored = []
        for t in themes:
            if t['form'] and t['form'] != (w['form'] or 'non-fiction'):
                continue
            sc = 0
            for k in t['kws']:
                exact = k.startswith('='); k = k.lstrip('=').lower()
                if k in kws:
                    sc += 2
                elif not exact and len(k) > 3 and any(re.search(r'\b' + re.escape(k) + r'\b', x) for x in kws):
                    sc += 1
            if sc >= 2:
                scored.append((sc, t['id']))
        scored.sort(reverse=True)
        if not only_unthemed:
            con.execute("DELETE FROM work_themes WHERE work_id=? AND source<>'manual'", (w['id'],))
        for sc, tid in scored[:4]:
            con.execute("INSERT OR IGNORE INTO work_themes(work_id,theme_id,score,source) VALUES (?,?,?,'keywords')", (w['id'], tid, sc))
        if scored:
            db.refresh_work_derived(con, w['id']); n += 1
    con.commit(); con.close()
    schedule_csv(1)
    return f'themes assigned to {n} works'


# ---------------------------------------------------------------- deletion and BIN
def delete_works(ids, with_files=False, user=''):
    """Delete records. Files go to LIBRARY/_BIN (when with_files) or become unlinked."""
    con = db.connect()
    moved = 0
    for wid in ids:
        if with_files:
            for f in con.execute('SELECT f.* FROM files f JOIN work_files wf ON wf.file_id=f.id WHERE wf.work_id=?', (wid,)).fetchall():
                try:
                    dst = files.move_to_bin(f['path'], 'deleted from website')
                    con.execute('''INSERT INTO removed_files(path,name,sha256,size,date_added,reason,moved_to,removed_at)
                                   VALUES (?,?,?,?,?,?,?,?)''', (f['path'], f['name'], f['sha256'], f['size'], f['date_added'], 'deleted', str(dst), now()))
                    con.execute('DELETE FROM files WHERE id=?', (f['id'],))
                    con.execute('DELETE FROM file_text WHERE file_id=?', (f['id'],))
                    moved += 1
                except OSError as e:
                    log.warning('delete: could not move %s to BIN: %s', f['path'], e)
        for t in ('work_files', 'work_themes', 'work_tags'):
            con.execute(f'DELETE FROM {t} WHERE work_id=?', (wid,))
        own = con.execute('SELECT cover FROM works WHERE id=?', (wid,)).fetchone()
        files.drop_own_cover(own and own[0])
        con.execute('DELETE FROM works WHERE id=?', (wid,))
        con.execute('DELETE FROM works_fts WHERE rowid=?', (wid,))
    con.commit(); con.close()
    schedule_csv(1)
    return moved


def bin_summary():
    b = files.bin_dir()
    if not b.exists():
        return dict(exists=False, files=0, size=0, groups=[])
    groups = []
    total_n = total_s = 0
    for child in sorted(b.iterdir()):
        n = s = 0
        if child.is_dir():
            for d, _, fs in os.walk(child):
                for x in fs:
                    if x == '.DS_Store':
                        continue
                    n += 1
                    try:
                        s += os.path.getsize(os.path.join(d, x))
                    except OSError:
                        pass
        elif child.name != '.DS_Store':
            n, s = 1, child.stat().st_size
        if n:
            groups.append(dict(name=child.name, files=n, size=s))
        total_n += n; total_s += s
    return dict(exists=True, files=total_n, size=total_s, groups=groups)


def bin_count():
    """How many files are in the BIN (without reading their sizes)."""
    return sum(x != '.DS_Store' for _, _, fs in os.walk(files.bin_dir()) for x in fs)


def bin_list(group, limit=500):
    base = files.bin_dir() / group
    out = []
    if base.is_dir():
        for d, _, fs in os.walk(base):
            for x in fs:
                if x != '.DS_Store':
                    p = Path(d) / x
                    out.append((str(p.relative_to(base)), p.stat().st_size))
                    if len(out) >= limit:
                        return out
    return sorted(out)


def empty_bin(group=None):
    """Permanently delete BIN contents (one group or all). Irreversible."""
    b = files.bin_dir()
    targets = [b / group] if group else [c for c in b.iterdir()] if b.exists() else []
    n = 0
    for t in targets:
        if not t.exists() or b not in t.resolve().parents:
            continue
        if t.is_dir():
            n += sum(len([x for x in fs if x != '.DS_Store']) for _, _, fs in os.walk(t))
            shutil.rmtree(t)
        else:
            t.unlink(); n += 1
    return n


# ---------------------------------------------------------------- OCR for scanned PDFs (search and identification)
def ocr_scans(limit=None):
    """Read the first pages of PDFs without a text layer with Tesseract, so they become searchable.
    The PDFs themselves are not changed; the text goes to the search index only."""
    from . import importer
    if not importer.ocr_langs():
        return 'OCR is not installed (tesseract)'
    con = db.connect()
    rows = con.execute('''SELECT f.id, f.path, wf.work_id FROM files f JOIN work_files wf ON wf.file_id=f.id
        WHERE f.filetype='pdf' AND coalesce(f.has_text,0)=0 AND f.missing=0 AND f.path NOT LIKE '@staging/%'
        AND f.id NOT IN (SELECT file_id FROM file_text WHERE text LIKE '[p1]%') ORDER BY f.id''').fetchall()
    con.close()
    rows = rows[:limit] if limit else rows
    done = empty = 0
    for i, r in enumerate(rows):
        STATE['ocr']['progress'] = f'{i}/{len(rows)} scans read'
        try:
            text = importer.ocr_pdf(files.abs_path(r['path']))
        except Exception as e:
            log.warning('ocr %s: %s', r['path'], e); text = ''
        if sum(ch.isalpha() for ch in text) < 100:
            text = '[p1] ' + text      # remember that it was tried
            empty += 1
        else:
            done += 1
        with db.tx() as c:
            c.execute('INSERT OR REPLACE INTO file_text(file_id,text) VALUES (?,?)', (r['id'], text[:20000]))
            db.reindex(c, r['work_id'])
        if i % 10 == 0:
            trim()
    return f'{done} scans now searchable' + (f', {empty} without readable text' if empty else '')
