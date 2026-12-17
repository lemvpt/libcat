"""APA 7 references, plain text and HTML (italics), from a works row."""
import html, re
from .db import jl


def _initials(given):
    parts = re.split(r'[\s]+', given.strip())
    out = []
    for p in parts:
        if not p:
            continue
        if '-' in p:
            out.append('-'.join(x[0] + '.' for x in p.split('-') if x))
        elif p.endswith('.') and len(p) <= 3:
            out.append(p)
        else:
            out.append(p[0] + '.')
    return ' '.join(out)


def person(name):
    """'Family, Given' -> 'Family, G.'; organisations and single names stay whole."""
    name = (name or '').strip()
    if ',' in name:
        fam, given = [x.strip() for x in name.split(',', 1)]
        return f'{fam}, {_initials(given)}' if given else fam
    return name


def people(names):
    ps = [person(n) for n in names if n]
    if not ps:
        return ''
    if len(ps) == 1:
        return ps[0]
    if len(ps) <= 20:
        return ', '.join(ps[:-1]) + ', & ' + ps[-1]
    return ', '.join(ps[:19]) + ', . . . ' + ps[-1]


def sentence_case(t):
    """APA asks for sentence case in titles of works; keep words with inner capitals or all-caps acronyms."""
    if not t:
        return ''
    out = []
    for i, w in enumerate(t.split(' ')):
        after_break = bool(out) and out[-1].endswith((':', '?', '!', '—', '.'))
        if i == 0 or after_break:
            out.append(w); continue
        parts = []
        for part in w.split('-'):
            core = re.sub(r'[^\w]', '', part)
            plain_cap = len(core) > 1 and core[0].isupper() and core[1:].islower()
            parts.append(part.lower() if plain_cap else part)
        out.append('-'.join(parts))
    return ' '.join(out)


def _join_title(title, subtitle, sc=True):
    f = sentence_case if sc else (lambda x: x or '')
    t = f(title or '')
    if subtitle:
        s = f(subtitle)
        t = f'{t}: {s[:1].upper() + s[1:]}'
    return t


def apa(w, series_name=None, sentence=True):
    """Return (text, html). sentence=False keeps titles as stored (proper nouns stay capitalised)."""
    authors = jl(w['authors'])
    eds = bool(w['editors_only'])
    who = people(authors)
    if who and eds:
        who += ' (Eds.).' if len(authors) > 1 else ' (Ed.).'
    elif who and not who.endswith('.'):
        who += '.'
    year = f"({w['year']})." if w['year'] else '(n.d.).'
    title = _join_title(w['title'], w['subtitle'], sentence)
    typ = w['type'] or ''
    ed = f"({w['edition']} ed.)" if w['edition'] and str(w['edition']) not in ('1', '1st') else ''
    vol = f"(Vol. {w['volume']})" if w['volume'] and typ not in ('article-journal',) else ''
    pub = (w['publisher'] or '').strip()
    cont = (w['container'] or '').strip()
    doi = (w['doi'] or '').strip()
    link = f'https://doi.org/{doi}' if doi and not doi.startswith('http') else doi

    if typ in ('article-journal', 'article'):
        tail_t = cont + (f", {w['volume']}" if w['volume'] else '')
        parts_t = [title + '.', (tail_t + '.') if tail_t else '']
        parts_h = [html.escape(title) + '.', (f'<i>{html.escape(cont)}</i>' + (f", <i>{html.escape(str(w['volume']))}</i>" if w['volume'] else '') + '.') if cont else '']
    elif typ in ('chapter', 'paper-conference'):
        inn = f'In {cont}' if cont else ''
        parts_t = [title + '.', (inn + '.') if inn else '', (pub + '.') if pub else '']
        parts_h = [html.escape(title) + '.', (f'In <i>{html.escape(cont)}</i>.') if cont else '', (html.escape(pub) + '.') if pub else '']
    elif typ == 'thesis':
        parts_t = [f'{title} [Doctoral dissertation or thesis].', (pub + '.') if pub else '']
        parts_h = [f'<i>{html.escape(title)}</i> [Thesis].', (html.escape(pub) + '.') if pub else '']
    elif typ == 'webpage':
        parts_t = [title + '.', (cont + '.') if cont else '']
        parts_h = [f'<i>{html.escape(title)}</i>.', (html.escape(cont) + '.') if cont else '']
    elif typ == 'comic' and series_name:
        parts_t = [f'{title} [Comic].', (pub + '.') if pub else '']
        parts_h = [f'<i>{html.escape(title)}</i> [Comic].', (html.escape(pub) + '.') if pub else '']
    else:   # book-like
        extra = ' '.join(x for x in (ed, vol) if x)
        parts_t = [f'{title}{(" " + extra) if extra else ""}.', (pub + '.') if pub else '']
        parts_h = [f'<i>{html.escape(title)}</i>{(" " + html.escape(extra)) if extra else ""}.', (html.escape(pub) + '.') if pub else '']

    if not who:   # no author: title moves to the author position
        first_t, rest_t = parts_t[0], parts_t[1:]
        first_h, rest_h = parts_h[0], parts_h[1:]
        text = ' '.join(x for x in [first_t, year, *rest_t] if x)
        htm = ' '.join(x for x in [first_h, year, *rest_h] if x)
    else:
        text = ' '.join(x for x in [who, year, *parts_t] if x)
        htm = ' '.join(x for x in [html.escape(who), year, *parts_h] if x)
    if link:
        text += ' ' + link
        htm += f' <a href="{html.escape(link)}" rel="noreferrer">{html.escape(link)}</a>'
    return re.sub(r'\.\.+', '.', text), re.sub(r'\.\.+', '.', htm)
