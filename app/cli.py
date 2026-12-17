"""Command line, run inside the container:
  python -m app.cli create-admin [USERNAME] [--password-stdin]
                                                    create an administrator (asks for the password)
  python -m app.cli set-password USERNAME           reset a password (asks for it)
  python -m app.cli list-users
  python -m app.cli import-catalog /path/catalog.sqlite [--replace]
                                                    load works/files/themes from the libcat catalog
  python -m app.cli scan | covers | reindex | csv | themes
"""
import getpass, json, sqlite3, sys
from . import auth, config, db, jobs


def ask_pw():
    while True:
        p1 = getpass.getpass('Password (10+ characters): ')
        p2 = getpass.getpass('Repeat: ')
        if p1 != p2:
            print('Passwords do not match.'); continue
        if len(p1) < auth.MIN_PW:
            print(f'At least {auth.MIN_PW} characters.'); continue
        return p1


def import_catalog(src, replace=False):
    con = db.connect()
    if con.execute('SELECT count(*) FROM works').fetchone()[0] and not replace:
        sys.exit('The app database already has records. Use --replace to overwrite catalog tables '
                 '(users, settings and the activity log are kept).')
    con.execute('ATTACH DATABASE ? AS src', (src,))
    srccols = lambda t: [r[1] for r in con.execute(f'PRAGMA src.table_info({t})')]
    mycols = lambda t: [r[1] for r in con.execute(f'PRAGMA main.table_info({t})')]
    for t in ('work_files', 'work_themes', 'work_tags', 'tags', 'works', 'files', 'file_text', 'series', 'themes', 'removed_files'):
        con.execute(f'DELETE FROM main.{t}')
    for t in ('works', 'files', 'work_files', 'series', 'themes', 'work_themes', 'file_text', 'removed_files'):
        cols = [c for c in mycols(t) if c in srccols(t)]
        if not cols:
            continue
        cl = ','.join(cols)
        where = ' WHERE in_bundle=0 OR in_bundle IS NULL' if t == 'files' and 'in_bundle' in srccols(t) else ''
        n = con.execute(f'INSERT INTO main.{t}({cl}) SELECT {cl} FROM src.{t}{where}').rowcount
        print(f'{t}: {n}')
    con.execute("UPDATE files SET missing=0")
    # tags: keywords used by 4+ works become tags (they stay as keywords too)
    rows = con.execute('''SELECT lower(trim(j.value)) k, count(*) n FROM works w, json_each(w.keywords) j
                          GROUP BY k HAVING n >= 4 ORDER BY k''').fetchall()
    for k, n in rows:
        con.execute('INSERT OR IGNORE INTO tags(name) VALUES (?)', (k,))
    con.execute('''INSERT OR IGNORE INTO work_tags(work_id, tag_id)
                   SELECT w.id, t.id FROM works w, json_each(w.keywords) j JOIN tags t ON t.name = lower(trim(j.value))''')
    print(f'tags: {len(rows)}')
    con.commit()
    con.execute('DETACH DATABASE src')
    print('building search index…')
    db.reindex_all(con)
    con.close()
    jobs.write_csv()
    print('done')


def main(argv):
    if not argv:
        print(__doc__); return
    db.init()
    cmd, rest = argv[0], argv[1:]
    if cmd == 'create-admin':
        args = [a for a in rest if not a.startswith('--')]
        name = args[0] if args else input('Username: ').strip()
        pw = sys.stdin.readline().rstrip('\n') if '--password-stdin' in rest else ask_pw()
        auth.create_user(name, pw, 'admin')
        print(f'Administrator {name} created.')
    elif cmd == 'set-password':
        if not rest:
            sys.exit('usage: set-password USERNAME')
        u = db.get().execute('SELECT id FROM users WHERE username=?', (rest[0],)).fetchone()
        if not u:
            sys.exit('no such user')
        auth.set_password(u[0], ask_pw()); auth.end_sessions(u[0])
        print('Password changed; existing sessions ended.')
    elif cmd == 'list-users':
        for r in db.get().execute('SELECT username, role, disabled, last_login FROM users ORDER BY username'):
            print(f"{r[0]:24} {r[1]:7} {'disabled' if r[2] else 'active':9} last login {r[3] or '-'}")
    elif cmd == 'import-catalog':
        if not rest:
            sys.exit('usage: import-catalog PATH [--replace]')
        import_catalog(rest[0], '--replace' in rest)
    elif cmd in ('scan', 'covers', 'themes'):
        jobs.STATE[cmd] = {}
        print({'scan': jobs.scan, 'covers': jobs.covers, 'themes': jobs.assign_themes}[cmd]())
    elif cmd == 'reindex':
        db.reindex_all(db.connect()); print('search index rebuilt')
    elif cmd == 'csv':
        jobs.write_csv(); print(f'written to {config.CSV_DIR}')
    else:
        print(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
