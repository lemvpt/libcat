"""Turns request parameters into one SQL query over works (filters, full-text search, sorting, paging)."""
import re, unicodedata
from . import config, db

MULTI = ('ft', 'theme', 'tag', 'area', 'type', 'lang')
TITLE_KEY = "ltrim(w.title, '\"“”‘’''«»¿¡([.…-_ ') COLLATE NOCASE"
SORTS = {
    'relevance': None,
    'title': TITLE_KEY + ' {d}',
    'author': "lower(json_extract(w.authors,'$[0]')) {d} NULLS LAST, " + TITLE_KEY,
    'year': 'w.year {d} NULLS LAST, ' + TITLE_KEY,
    'added': 'w.date_added {d}, w.id {d}',
}


def fts_query(text, column=None):
    """User text -> safe FTS5 MATCH expression. Words are ANDed, the last one is a prefix.
    "quoted phrases" are kept together; a leading - excludes a word. Names are stored as "Family, Given", so a quoted
    name without a comma is looked up in that order too."""
    text = (text or '').strip()
    if not text:
        return None
    parts = re.findall(r'(-?)"([^"]+)"|(-?)(\S+)', text)
    pos, neg = [], []
    for neg1, phrase, neg2, word in parts:
        t = phrase or word
        t = re.sub(r'["*^:(){}]', ' ', t).strip()
        if not t:
            continue
        term = '"' + t + '"'
        names = t.split()
        if column == 'people' and phrase and ',' not in t and 1 < len(names) < 9:
            term = '(' + ' OR '.join('"' + ' '.join(names[i:] + names[:i]) + '"' for i in range(len(names))) + ')'
        (neg if (neg1 or neg2) else pos).append(term)
    if not pos:
        return None
    if pos[-1][-1] == '"' and not parts[-1][1] and len(pos[-1]) > 4:   # last bare word: prefix search
        pos[-1] = pos[-1] + '*'
    expr = ' AND '.join(pos) + ''.join(f' NOT {n}' for n in neg)
    return f'{{{column}}}: ({expr})' if column else expr


def date_bound(s, end=False):
    s = (s or '').strip()
    if not re.fullmatch(r'\d{4}(-\d{2}(-\d{2})?)?', s):
        return None
    if len(s) == 4:
        s += '-12-31' if end else '-01-01'
    elif len(s) == 7:
        s += '-31' if end else '-01'
    return s + ('T23:59:59' if end else '')


def to_int(s):
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return None


def build(params, is_admin, count_only=False):
    """params: dict of str -> str|list. Returns (sql, args) for the page of rows and (csql, cargs) for the count."""
    where, args, joins = [], [], []
    order = None
    if not is_admin:
        where.append("w.visibility='public'")
    elif params.get('vis') in ('public', 'hidden', 'pending'):
        where.append('w.visibility=?'); args.append(params['vis'])
    else:
        where.append("w.visibility<>'pending'")      # imports waiting for approval are listed on their own page

    match_exprs = []
    q = fts_query(params.get('q'))
    if q:
        match_exprs.append(q if params.get('in') != 'meta' else f'{{title people meta}}: ({q})')
    for field, col in (('title', 'title'), ('author', 'people')):
        e = fts_query(params.get(field), col)
        if e:
            match_exprs.append(e)
    if match_exprs:
        joins.append('JOIN works_fts ON works_fts.rowid=w.id')
        where.append('works_fts MATCH ?'); args.append(' AND '.join(f'({e})' for e in match_exprs))

    for field, col in (('publisher', 'w.publisher'), ('container', 'w.container')) + ((('notes', 'w.notes'),) if is_admin else ()):
        v = (params.get(field) or '').strip()
        if v:
            where.append(f'{col} LIKE ?'); args.append(f'%{v}%')
    v = (params.get('ident') or '').strip()
    if v:
        where.append('(w.doi LIKE ? OR replace(w.isbn,\'-\',\'\') LIKE ? OR w.citekey=?)')
        args += [f'%{v}%', f"%{v.replace('-', '')}%", v]
    v = (params.get('kw') or '').strip()
    if v:
        where.append("EXISTS (SELECT 1 FROM json_each(w.keywords) WHERE value LIKE ?)"); args.append(f'%{v}%')

    if params.get('form') in config.FORMS:
        where.append('w.form=?'); args.append(params['form'])
    for key, col in (('area', 'w.area'), ('type', 'w.type'), ('lang', 'w.language')):
        vals = [x for x in params.get(key, []) if x]
        if vals:
            where.append(f"{col} IN ({','.join('?' * len(vals))})"); args += vals
    fts_ = [x for x in params.get('ft', []) if x]
    if fts_:
        mode = params.get('ftmode', 'any')
        if mode == 'primary':
            where.append(f"w.primary_filetype IN ({','.join('?' * len(fts_))})"); args += fts_
        else:   # any file of the work, alternatives included
            where.append(f"""EXISTS (SELECT 1 FROM work_files wf JOIN files f ON f.id=wf.file_id
                WHERE wf.work_id=w.id AND f.filetype IN ({','.join('?' * len(fts_))}))"""); args += fts_
    th = [x for x in params.get('theme', []) if x]
    if th:
        where.append(f"EXISTS (SELECT 1 FROM work_themes t WHERE t.work_id=w.id AND t.theme_id IN ({','.join('?' * len(th))}))")
        args += th
    if params.get('notheme'):
        where.append('NOT EXISTS (SELECT 1 FROM work_themes t WHERE t.work_id=w.id)')
    tg = [to_int(x) for x in params.get('tag', []) if to_int(x)]
    if tg:
        where.append(f"EXISTS (SELECT 1 FROM work_tags t WHERE t.work_id=w.id AND t.tag_id IN ({','.join('?' * len(tg))}))")
        args += tg
    sid = to_int(params.get('series'))
    if sid:
        where.append('w.series_id=?'); args.append(sid)
        order = order or "CAST(w.series_index AS REAL), w.series_index, w.year"
    folder = (params.get('folder') or '').strip('/')
    if folder:
        where.append("""EXISTS (SELECT 1 FROM work_files wf JOIN files f ON f.id=wf.file_id
            WHERE wf.work_id=w.id AND wf.role='primary' AND f.path LIKE ? ESCAPE '\\')""")
        args.append(folder.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '/%')
    y1, y2 = to_int(params.get('year_from')), to_int(params.get('year_to'))
    if y1:
        where.append('w.year>=?'); args.append(y1)
    if y2:
        where.append('w.year<=?'); args.append(y2)
    if params.get('noyear'):
        where.append('w.year IS NULL')
    a1, a2 = date_bound(params.get('added_from')), date_bound(params.get('added_to'), True)
    if a1:
        where.append('w.date_added>=?'); args.append(a1)
    if a2:
        where.append('w.date_added<=?'); args.append(a2)
    if params.get('hasnotes') and is_admin:        # notes are shown to administrators only
        where.append("trim(coalesce(w.notes,''))<>''")
    if params.get('review'):
        where.append('w.needs_review=1')
    if params.get('nofile'):
        where.append("NOT EXISTS (SELECT 1 FROM work_files wf WHERE wf.work_id=w.id AND wf.role='primary')")
    if params.get('missing'):
        where.append("EXISTS (SELECT 1 FROM work_files wf JOIN files f ON f.id=wf.file_id WHERE wf.work_id=w.id AND f.missing=1)")

    sort = params.get('sort') or ('relevance' if match_exprs else 'title')
    d = 'DESC' if params.get('dir') == 'desc' or (sort == 'added' and params.get('dir') != 'asc') else 'ASC'
    if sort == 'relevance' and match_exprs:
        order_sql = 'bm25(works_fts, 8.0, 5.0, 2.0, 1.0)'
    else:
        order_sql = order if (order and sort in ('relevance', 'title') and sid) else \
            (SORTS.get(sort) or SORTS['title']).format(d=d)

    base = ' '.join(['FROM works w', *joins]) + (' WHERE ' + ' AND '.join(where) if where else '')
    page = max(1, to_int(params.get('page')) or 1)
    per = min(max(to_int(params.get('per')) or config.PAGE_SIZE, 12), 500)
    sql = (f"""SELECT w.*, (SELECT name FROM series s WHERE s.id=w.series_id) series_name,
        (SELECT f.id FROM work_files wf JOIN files f ON f.id=wf.file_id WHERE wf.work_id=w.id
           ORDER BY wf.role='primary' DESC, f.filetype='pdf' DESC LIMIT 1) cover_file
        {base} ORDER BY {order_sql} LIMIT {per} OFFSET {(page - 1) * per}""")
    return sql, args, f'SELECT count(*) {base}', list(args), page, per


def run(params, is_admin):
    sql, args, csql, cargs, page, per = build(params, is_admin)
    con = db.get()
    try:
        total = con.execute(csql, cargs).fetchone()[0]
        rows = con.execute(sql, args).fetchall()
        err = None
    except Exception as e:   # malformed FTS input should never break the page
        total, rows, err = 0, [], str(e)
    return rows, total, page, per, err


def ids(params, is_admin):
    """All matching work ids (for bulk actions)."""
    sql, args, csql, cargs, _, _ = build({**params, 'page': '1', 'per': '500'}, is_admin)
    base = csql.replace('SELECT count(*)', 'SELECT w.id', 1)
    return [r[0] for r in db.get().execute(base, cargs)]


def fold(s):
    """Lower case, without accents."""
    s = s.lower()
    return s if s.isascii() else ''.join(c for c in unicodedata.normalize('NFD', s) if not unicodedata.combining(c))


def record_texts(con, is_admin, where='1', args=()):
    """(record, everything in its fields as one folded text) for the search field of a list: not the text of the documents.
    Notes only for administrators, as on the record page."""
    label = {'themes': {r[0]: r[1] for r in con.execute('SELECT id, label FROM themes')},
             'series': {r[0]: r[1] for r in con.execute('SELECT id, name FROM series')}, 'tags': {}}
    for wid, name in con.execute('SELECT x.work_id, t.name FROM work_tags x JOIN tags t ON t.id=x.tag_id'):
        label['tags'].setdefault(wid, []).append(name)
    vis = "w.visibility<>'pending'" if is_admin else "w.visibility='public'"
    for w in con.execute(f'SELECT w.* FROM works w WHERE {vis} AND {where}', args):
        parts = [w['title'], w['subtitle'], *db.jl(w['authors']), w['publisher'], w['container'], w['year'], w['doi'], w['isbn'], w['citekey'], w['url'],
                 w['form'], w['type'], w['language'], config.AREAS.get(w['area']), *db.jl(w['filetypes']), label['series'].get(w['series_id']),
                 *(label['themes'].get(t, t) for t in db.jl(w['themes'])), *label['tags'].get(w['id'], ()), *db.jl(w['keywords']), w['summary'],
                 w['notes'] if is_admin else None]
        yield w, fold(' '.join(str(p) for p in parts if p))
