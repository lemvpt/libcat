"""Catalog tools shared by the record pages and settings: standard file names and renaming,
author-name variants and merging."""
import json, os, re, time, unicodedata
from difflib import SequenceMatcher
from . import db, files
from .db import jl


# ---------------------------------------------------------------- standard file names
def work_row(con, wid):
    return con.execute('''SELECT w.*, s.name series_name FROM works w LEFT JOIN series s ON s.id=w.series_id
                          WHERE w.id=?''', (wid,)).fetchone()


def work_files(con, wid):
    return con.execute('''SELECT f.*, wf.role, wf.note FROM work_files wf JOIN files f ON f.id=wf.file_id
        WHERE wf.work_id=? ORDER BY CASE wf.role WHEN 'primary' THEN 0 WHEN 'alternative' THEN 1 WHEN 'part' THEN 2 ELSE 3 END, f.path''',
                       (wid,)).fetchall()


def standard_path(w, f, fl=None):
    """Where the naming convention would put this file (folder kept, name standardised)."""
    folder = os.path.dirname(f['path'])
    base = files.base_name(w, w['series_name'] if 'series_name' in w.keys() else None)
    ext = (f['ext'] or os.path.splitext(f['path'])[1].lstrip('.')).lower()
    role = f['role'] if 'role' in f.keys() else 'primary'
    if role == 'part':
        return f['path']
    if role == 'ancillary':
        stem = os.path.splitext(os.path.basename(f['path']))[0]
        return f"{folder}/{base} [{files.clean(stem)}].{ext}".lstrip('/')
    name = f'{base}.{ext}'
    if role != 'primary' and fl:
        same = [x for x in fl if x['id'] != f['id'] and (x['ext'] or '').lower() == ext and x['role'] in ('primary', 'alternative')]
        if same:
            name = f"{base} [{'scan' if not f['has_text'] and ext == 'pdf' else 'alt'}{'' if len(same) == 1 else ' ' + str(len(same))}].{ext}"
    return f'{folder}/{name}'.lstrip('/')


def rename_to_standard(wid, only=None):
    """Rename a record's files (or only the file ids in `only`) to the standard name, in the same folder.
    Returns (renamed [(from, to)], problems [str]). Files that are missing or whose target exists are skipped."""
    con = db.get()
    w = work_row(con, wid)
    fl = work_files(con, wid)
    done, problems = [], []
    for f in fl:
        if only is not None and f['id'] not in only:
            continue
        new = standard_path(w, f, fl)
        if new == f['path'] or f['missing']:
            continue
        try:
            files.rename(f['path'], new)
        except FileExistsError:
            problems.append(f'{new} already exists'); continue
        except OSError as e:
            problems.append(f"{f['path']}: {e}"); continue
        with db.tx() as c:
            c.execute('UPDATE files SET path=?, name=? WHERE id=?', (new, os.path.basename(new), f['id']))
            db.reindex(c, wid)
        done.append((f['path'], new))
    return done, problems


# ---------------------------------------------------------------- author name variants
def fold(s):
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode().lower()
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9 ]+', ' ', s)).strip()


def split_name(name):
    """'Family, Given' or 'Given Family' -> (family, given). Organisations keep the whole name as family."""
    name = name.strip()
    if ',' in name:
        fam, given = name.split(',', 1)
        return fam.strip(), given.strip()
    if files.ORG.search(name) or len(name.split()) > 3 or ' ' not in name:
        return name, ''
    parts = name.split()
    return parts[-1], ' '.join(parts[:-1])


def _given_tokens(g):
    return [t for t in re.split(r'[\s.\-]+', fold(g)) if t]


def _compatible(a, b):
    """Given names that can be the same person: 'Jeremy N.' ~ 'Jeremy' ~ 'J. N.'; 'John' !~ 'Jane'."""
    if not a or not b:
        return False
    for x, y in zip(a, b):
        if x == y or (len(x) == 1 and y.startswith(x)) or (len(y) == 1 and x.startswith(y)):
            continue
        return False
    return True


def group_key(variants):
    return '|'.join(sorted(variants))


_cache = {'t': 0, 'admin': None, 'groups': None}


def author_groups(con, include_hidden=True, use_cache=True):
    """Clusters of author strings that probably name the same person. Each group:
    dict(key, names=[(name, n)], suggested). Ignored groups (settings 'author_ignore') are left out."""
    if use_cache and _cache['groups'] is not None and _cache['admin'] == include_hidden and time.time() - _cache['t'] < 60:
        return _cache['groups']
    vis = "AND w.visibility<>'pending'" if include_hidden else "AND w.visibility='public'"
    counts = {r[0]: r[1] for r in con.execute(f'''SELECT trim(j.value), count(DISTINCT w.id) FROM works w, json_each(w.authors) j
        WHERE trim(j.value) <> '' {vis} GROUP BY trim(j.value)''')}
    fams = {}       # folded family -> [(name, given tokens)]
    for name in counts:
        fam, given = split_name(name)
        if fam:
            fams.setdefault(fold(fam), []).append((name, _given_tokens(given)))

    # families that differ by a typo or a letter (same initial, similar length, ratio >= .9) are compared together
    keys = sorted(fams)
    alias = {k: k for k in keys}
    buckets = {}
    for k in keys:
        if len(k) >= 6 and ' ' not in k:
            buckets.setdefault(k[0], []).append(k)
    for ks in buckets.values():
        for i, a in enumerate(ks):
            for b in ks[i + 1:]:
                if abs(len(a) - len(b)) > 1:
                    continue
                sm = SequenceMatcher(None, a, b)
                if sm.real_quick_ratio() >= .9 and sm.quick_ratio() >= .9 and sm.ratio() >= .9:
                    alias[b] = alias[a]
    merged = {}
    for k, v in fams.items():
        merged.setdefault(alias[k], []).extend(v)

    groups = []
    for members in merged.values():
        if len(members) < 2:
            continue
        with_given = [m for m in members if m[1]]
        bare = [m for m in members if not m[1]]
        # union-find over compatible given names
        parent = list(range(len(with_given)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]; i = parent[i]
            return i
        for i in range(len(with_given)):
            for j in range(i + 1, len(with_given)):
                if _compatible(with_given[i][1], with_given[j][1]):
                    parent[find(i)] = find(j)
        clusters = {}
        for i, m in enumerate(with_given):
            clusters.setdefault(find(i), []).append(m[0])
        clusters = list(clusters.values())
        # a family name with no given name only joins when there is exactly one person with that family name
        if bare:
            if len(clusters) == 1:
                clusters[0] += [m[0] for m in bare]
            elif not clusters:
                clusters = [[m[0] for m in bare]]
        for names in clusters:
            if len(names) < 2:
                continue
            suggested = sorted(names, key=lambda n: (',' not in n, -counts[n], -len(n), n))[0]
            groups.append(dict(key=group_key(names), names=sorted(((n, counts[n]) for n in names), key=lambda x: -x[1]),
                               suggested=suggested))
    ignored = set(jl(db.setting('author_ignore', '[]')))
    groups = [g for g in groups if g['key'] not in ignored]
    groups.sort(key=lambda g: fold(split_name(g['suggested'])[0]))
    _cache.update(t=time.time(), admin=include_hidden, groups=groups)
    return groups


def forget_cache():
    _cache['groups'] = None


def merge_authors(variants, canonical):
    """Replace every variant by `canonical` in all records. Returns the ids of the records changed."""
    variants = {v.strip() for v in variants if v.strip()}
    canonical = canonical.strip()
    con = db.get()
    changed = []
    with db.tx() as c:
        rows = c.execute(f'''SELECT DISTINCT w.id, w.authors FROM works w, json_each(w.authors) j
            WHERE trim(j.value) IN ({','.join('?' * len(variants))})''', list(variants)).fetchall()
        for r in rows:
            out = []
            for a in jl(r['authors']):
                a2 = canonical if a.strip() in variants else a
                if a2 not in out:
                    out.append(a2)
            c.execute('UPDATE works SET authors=?, updated_at=? WHERE id=?',
                      (json.dumps(out, ensure_ascii=False), time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), r['id']))
            db.reindex(c, r['id'])
            changed.append(r['id'])
    forget_cache()
    return changed
