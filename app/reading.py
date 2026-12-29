"""Where each user is in each file they read: the reading position, and whether they marked it as read.
The shared yearly login stores nothing here (several people use it).
progress.done: 0 being read, 1 read; -1 and -2 are the same two after "mark as unread", kept only so that it can be undone."""
import json

from . import auth, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS progress (user_id INTEGER, file_id INTEGER, loc TEXT, frac REAL DEFAULT 0,
  done INTEGER DEFAULT 0, at TEXT, PRIMARY KEY (user_id, file_id));
CREATE INDEX IF NOT EXISTS progress_by_file ON progress(file_id);
CREATE TRIGGER IF NOT EXISTS progress_file AFTER DELETE ON files BEGIN DELETE FROM progress WHERE file_id=old.id; END;
CREATE TRIGGER IF NOT EXISTS progress_user AFTER DELETE ON users BEGIN DELETE FROM progress WHERE user_id=old.id; END;
"""
# One row per record: what is being read goes before what was read, the main file before the others, then the latest.
PICK = """SELECT p.*, wf.work_id, wf.role, row_number() OVER (PARTITION BY wf.work_id
            ORDER BY p.done, wf.role='primary' DESC, p.at DESC) k
          FROM progress p JOIN work_files wf ON wf.file_id=p.file_id WHERE p.user_id=? AND p.done>=0"""


def percent(frac):
    """0–100 for display; 100 only at the very end, and never 0 once started."""
    frac = min(1.0, max(0.0, frac or 0))
    return 100 if frac >= .995 else max(1, min(99, round(frac * 100)))


def _view(r):
    return {'file_id': r['file_id'], 'loc': r['loc'] or '', 'frac': r['frac'] or 0, 'pct': percent(r['frac']), 'done': bool(r['done']), 'at': r['at']}


def of_file(user, fid):
    if not user or auth.is_shared(user):
        return None
    r = db.get().execute('SELECT * FROM progress WHERE user_id=? AND file_id=? AND done>=0', (user['id'], fid)).fetchone()
    return _view(r) if r else None


def of_works(user, ids):
    """{record id: progress} for a page of records."""
    ids = [int(i) for i in ids]
    if not user or auth.is_shared(user) or not ids:
        return {}
    rows = db.get().execute(f"SELECT * FROM ({PICK} AND wf.work_id IN ({','.join('?' * len(ids))})) WHERE k=1", (user['id'], *ids))
    return {r['work_id']: _view(r) for r in rows}


SHOW = {'reading': 'p.done=0', 'read': 'p.done=1', 'all': '1'}
ORDER = {'at': 'p.at DESC', 'progress': 'CASE WHEN p.done=1 THEN 1 ELSE p.frac END DESC, p.at DESC'}


def _vis(admin):
    return "w.visibility<>'pending'" if admin else "w.visibility='public'"


def current(user, admin, show='reading', sort='at'):
    """The records a user is reading, has read, or both: (rows for the list, {record id: progress})."""
    rows = db.get().execute(f'''SELECT w.*, (SELECT name FROM series s WHERE s.id=w.series_id) series_name,
            (SELECT f.id FROM work_files x JOIN files f ON f.id=x.file_id WHERE x.work_id=w.id
               ORDER BY x.role='primary' DESC, f.filetype='pdf' DESC LIMIT 1) cover_file
        FROM ({PICK}) p JOIN works w ON w.id=p.work_id WHERE p.k=1 AND {SHOW[show]} AND {_vis(admin)} ORDER BY {ORDER[sort]}''',
                            (user['id'],)).fetchall()
    return rows, of_works(user, [r['id'] for r in rows])


def count(user, admin, state='p.done=0'):
    if not user or auth.is_shared(user):
        return 0
    return db.get().execute(f'''SELECT count(DISTINCT w.id) FROM progress p JOIN work_files wf ON wf.file_id=p.file_id
        JOIN works w ON w.id=wf.work_id WHERE p.user_id=? AND {state} AND {_vis(admin)}''', (user['id'],)).fetchone()[0]


def save(user, fid, loc, frac, page=None):
    """Store a position. Reading starts after page 2 (or at the end of something shorter); from then on every position
    counts. A file marked as read stays marked while it is opened again."""
    with db.tx() as c:
        if page is not None and page <= 2 and frac < .995 and \
                not c.execute('SELECT 1 FROM progress WHERE user_id=? AND file_id=? AND done>=0', (user['id'], fid)).fetchone():
            return
        c.execute('''INSERT INTO progress(user_id,file_id,loc,frac,done,at) VALUES (?,?,?,?,0,?)
            ON CONFLICT(user_id,file_id) DO UPDATE SET loc=excluded.loc, frac=excluded.frac, at=excluded.at, done=max(done,0)''',
                  (user['id'], fid, loc, frac, auth.now()))


def mark_read(user, fid):
    """Also for a file that was never opened in the reader."""
    with db.tx() as c:
        c.execute('''INSERT INTO progress(user_id,file_id,loc,frac,done,at) VALUES (?,?,'',0,1,?)
            ON CONFLICT(user_id,file_id) DO UPDATE SET loc=CASE WHEN done<0 THEN '' ELSE loc END, frac=CASE WHEN done<0 THEN 0 ELSE frac END, done=1''',
                  (user['id'], fid, auth.now()))


def forget(user, fid):
    """Back to unread, as if the record that has this file had never been opened."""
    with db.tx() as c:
        c.execute('''DELETE FROM progress WHERE user_id=? AND (file_id=? OR file_id IN
            (SELECT b.file_id FROM work_files a JOIN work_files b ON b.work_id=a.work_id WHERE a.file_id=?))''', (user['id'], fid, fid))


def undo(user, fids):
    """Take back the last mark: read → being read (unread when there is no position), unread → what it was."""
    with db.tx() as c:
        for fid in fids:
            key = (user['id'], fid)
            c.execute("DELETE FROM progress WHERE user_id=? AND file_id=? AND done=1 AND loc='' AND frac=0", key)
            c.execute('UPDATE progress SET done=CASE done WHEN -2 THEN 1 ELSE 0 END WHERE user_id=? AND file_id=?', key)


def mark_works(user, admin, wids, read):
    """Mark records of the reading list as read or unread, in whichever of their files the user was. Returns the files changed."""
    wids = sorted(set(wids))
    if not wids:
        return []
    with db.tx() as c:
        fids = [r[0] for r in c.execute(f'''SELECT DISTINCT p.file_id FROM progress p JOIN work_files wf ON wf.file_id=p.file_id
            JOIN works w ON w.id=wf.work_id WHERE p.user_id=? AND {'p.done=0' if read else 'p.done>=0'} AND {_vis(admin)}
              AND w.id IN (SELECT value FROM json_each(?))''', (user['id'], json.dumps(wids)))]
        for fid in fids:
            c.execute(f"UPDATE progress SET done={'1' if read else '-1-done'} WHERE user_id=? AND file_id=?", (user['id'], fid))
    return fids


def marked(user, fids):
    """How many of these files still carry a mark, and the title when it is one: for the message with Undo."""
    rows = db.get().execute('''SELECT DISTINCT w.id, w.title, p.done FROM progress p JOIN work_files wf ON wf.file_id=p.file_id JOIN works w ON w.id=wf.work_id
        WHERE p.user_id=? AND p.done<>0 AND p.file_id IN (SELECT value FROM json_each(?))''', (user['id'], json.dumps(fids))).fetchall()
    n = len({r['id'] for r in rows})
    return {'n': n, 'title': rows[0]['title'], 'read': rows[0]['done'] == 1} if n else None


def main_file(c, wid):
    r = c.execute("SELECT file_id FROM work_files WHERE work_id=? AND role='primary' ORDER BY file_id LIMIT 1", (wid,)).fetchone()
    return r[0] if r else None


def main_changed(c, wid, before):
    """After an edit: when another file became the main one, everyone's progress in the old main file goes."""
    if before and main_file(c, wid) != before:
        c.execute('DELETE FROM progress WHERE file_id=?', (before,))


def loss(user, fid):
    """What changing the main file would discard, as words for the warning ('' when nothing)."""
    if not fid:
        return ''
    rows = db.get().execute('SELECT * FROM progress WHERE file_id=? AND done>=0', (fid,)).fetchall()
    mine = next((_view(r) for r in rows if user and r['user_id'] == user['id']), None)
    others = len(rows) - bool(mine)
    parts = []
    if mine:
        parts.append(f"your reading progress ({'marked as read' if mine['done'] else str(mine['pct']) + '%'})")
    if others:
        parts.append(f"the reading progress of {others} {'other ' if mine else ''}user{'s' if others > 1 else ''}")
    return f"This discards {' and '.join(parts)} in the current main file." if parts else ''
