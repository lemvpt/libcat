"""Finding a document's own abstract or description. Nothing here writes a summary: the text is copied from the
file, from the publisher's page for its DOI, or from an open catalogue.

1. the file: a labelled abstract (Abstract, Resumo, Résumé...) near the start, an EPUB's description, a saved page's own
2. by DOI: Crossref, the publisher's page (doi.org), DataCite, OpenAlex, Europe PMC
3. by ISBN: Open Library, Google Books

Only the DOI or ISBN is sent. A text that looks cut off, garbled or foreign to the document is dropped."""
import html, ipaddress, json, logging, re, socket, unicodedata
import urllib.error, urllib.parse, urllib.request
from html.parser import HTMLParser

log = logging.getLogger('ler.import')
MIN, MAX = 200, 6000

# ---------------------------------------------------------------- text from PDFs
_HEAD = re.compile(r"(?im)^[ \t\W\d]{0,6}(a\s?b\s?s\s?t\s?r\s?a\s?c\s?to?|resumo|r[ée]sum[ée]|resumen|executive summary|summary|"
                   r"sum[áa]rio executivo|zusammenfassung)\b[ \t]*[\])]?[ \t]*(?:[.:\-—–|]+|$|(?=[A-Z“\"']))")
_END = re.compile(
    r"(?im)^[ \t\W]{0,4}(?:(?:\d{1,2}|[IVX]{1,3})?[.)]?\s{0,4}(?:i\s?n\s?t\s?r\s?o\s?d\s?u\s?c\s?t\s?i\s?o\s?n|introdu[çc][ãa]o|introducci[oó]n)\b|"
    r"(?:author )?key\s?-?\s?words?\b|palavras[\s-]*chave|palabras[\s-]*clave|mots[\s-]*cl|descritores\b|index terms|categories (?:and|&) subject|"
    r"general terms|acm classification|acm reference|ccs concepts?|permission to|copyright|©|\(c\) \d{4}|r[ée]sum[ée]\b|resumo\b|resumen\b|"
    r"abstract\b|(?:table of )?contents\b|article (?:info|history)|\[p\d+\]|1\.?\s+[A-Z][a-z]+|I\.\s+[A-Z]|jel class|correspond|acknowledg|"
    r"references\b|received\b|doi\b|https?:|to cite this|citation:|biographical notes)")
# the licence note ACM papers carry at the foot of the first column, in the middle of the abstract
_PERMIT = re.compile(r"(?:^[∗*†][^\n]*\n+)*^\s*Permission to (?:make|copy)[\s\S]{100,1800}?(?:doi\.org/\S+|\$\d+\.\d\d)[^\n]*\n(?:\s*Paper \d+\s*\n)?", re.M)
_JUNK = re.compile(r"(?i)^\s*(?:\[p\d+\]|\d{1,4}|page \d+.*|downloaded (?:from|by).*|this content downloaded.*|all use subject to.*|"
                   r".*sagepub\.com.*|https?://\S+|www\.\S+|\S+@\S+|vol\.? ?\d+.*|(?:nih-pa )?author manuscript|go to:|article history:?|"
                   r"(?:received|accepted|available online|revised)\b.{0,60}\d{4})\s*$")
_LIG = {'ﬁ': 'fi', 'ﬂ': 'fl', 'ﬀ': 'ff', 'ﬃ': 'ffi', 'ﬄ': 'ffl', 'ﬅ': 'ft', '\u00ad': '', '\u00a0': ' ', '\u200b': '', '\ufeff': '',
        '\x0c': '\n', '\r': '', '-‐': '-', '‐': '-'}
_LABEL = re.compile(r'^(?:[•▪●]|(?:Purpose|Design/methodology/approach|Findings|Research limitations(?:/implications)?|Practical implications|'
                    r'Social implications|Originality/value|Paper type|Objectives?|Background|Methods?|Results?|Conclusions?|Aims?|Setting)\s*(?:[:–—-]|\.(?!$)))')
_PREFIX = set('trans inter pro con com pre dis non sub over under out re anti counter micro macro meta multi neuro bio psycho socio '
              'geo hyper techno post super semi auto fore mis para tele cyber thermo photo electro'.split())


class _Words:
    """How many records use a word, from the search index: tells 'inter-\\nface' from 'user-\\ncentred'."""

    def __init__(self, con, text):
        self.con, self.text, self.seen = con, text.lower(), {}
        try:
            con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.word_use USING fts5vocab('main', 'works_fts', 'row')")
        except Exception:
            self.con = None

    def n(self, w):
        w = ''.join(ch for ch in unicodedata.normalize('NFKD', w.lower()) if not unicodedata.combining(ch))
        if w not in self.seen:
            r = self.con.execute('SELECT doc FROM temp.word_use WHERE term=?', (w,)).fetchone() if self.con else None
            self.seen[w] = r[0] if r else 0
        return self.seen[w]

    def keep_hyphen(self, a, b):
        if b[0].isupper():
            return True
        if f'{a}-{b}'.lower() in self.text:
            return True
        if self.n(a + b) >= 3 or a.lower() in _PREFIX or len(a) < 3 or len(b) < 3:
            return False
        return self.n(a) >= 20 and self.n(b) >= 20


def tidy(raw, vocab):
    """Lines of a PDF column as running text: words joined again, page furniture dropped, paragraphs kept."""
    t = raw
    for a, b in _LIG.items():
        t = t.replace(a, b)
    t = unicodedata.normalize('NFC', re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', t))
    out, gap = '', False
    for ln in (x.strip() for x in t.split('\n')):
        if not ln:
            gap = True; continue
        if _JUNK.match(ln):
            continue
        cut = re.search(r"([^\W\d_]+)-$", out)
        nxt = re.match(r"[^\W\d_]+", ln)
        if not out:
            out = ln
        elif cut and nxt:
            out = (out if vocab.keep_hyphen(cut.group(1), nxt.group(0)) else out[:-1]) + ln
        elif gap and re.search(r'[.!?:”")]$', out) and (ln[0].isupper() or ln[0] in '•“"('):
            out += '\n\n' + ln
        elif _LABEL.match(ln) and out[-1] in '.!?)':
            out += '\n' + ln
        else:
            out += ' ' + ln
        gap = False
    out = re.sub(r'[ \t]+', ' ', out)
    out = re.sub(r' ([,;:!?)]|\.(?!\d))', r'\1', out)
    out = re.sub(r"\s*(?:©|\(c\)|Copyright|Crown Copyright)\s*(?:©|\(c\))?\s*(?:19|20)\d\d\b.{0,160}$", '', out)
    out = re.sub(r"\s*(?:All rights reserved|Published by Elsevier)[^.]*\.?$", '', out)
    return out.strip(' \n:–—|]')


def sound(s, vocab):
    """Whether an extracted text reads as a whole abstract. When in doubt, no."""
    if not MIN <= len(s) <= 2700:
        return False
    if not re.match(r'^["“‘\'(\[¿]?[A-ZÀ-Þ0-9]', s) or not re.search(r'[.!?]["”’\')\]]*$', s):
        return False
    if re.match(r'(?i)(\d+ )?(introduction|(author )?key ?words|table \d|figure \d|article (info|history)|acm reference)\b', s):
        return False
    if re.search(r'\S@\S+\.\w|(?i:permission to make|all rights reserved|key ?words:|palavras-chave|author manuscript|manuscript received|\(e\.g\., figure|see figure \d|peer-reviewed and accepted|table of contents)|\.{5}|(?:\b\w ){6}|�|\(cid:|[\ue000-\uf8ff]', s):
        return False
    if re.search(r'\b(University|Universität|Institute|Department|Universidade) (of|de|do)?\b', s[:90]) and not re.match(r'(This|The|In|We|At)\b', s):
        return False
    ws = re.findall(r"[^\W\d_]+", s)
    long = [w for w in ws if len(w) >= 4 and w.islower()]
    if len(ws) < 30 or sum(len(w) == 1 and w.lower() not in 'aieoàéóy' for w in ws) / len(ws) > .04:
        return False
    if len(re.findall(r'\[\d+(?:, ?\d+)*\]', s)) > 2 or re.search(r'\(Figure \d|\(Fig\. \d', s):       # body text, not an abstract
        return False
    # scans read badly: too many words no other record uses
    return not (vocab.con and len(long) > 20 and sum(vocab.n(w) == 0 for w in set(long)) / len(set(long)) > .08)


def from_text(text, con, limit=16000):
    """The labelled abstract near the start of a document's text, or ''."""
    text = text or ''
    vocab = _Words(con, text)
    head = _PERMIT.sub('\n', text[:limit + 8000])
    for m in _HEAD.finditer(head[:limit]):
        rest = head[m.end():m.end() + 6000]
        if _HEAD.search(rest[:MIN]):       # a title that begins with 'Abstract', or two headings together: the next one counts
            continue
        end = next((e for e in _END.finditer(rest) if len(rest[:e.start()].strip()) > MIN), None)
        if not end:
            continue
        s = tidy(rest[:end.start()], vocab)
        if sound(s, vocab):
            return s
    return ''


# ---------------------------------------------------------------- text from web pages and catalogues
def plain(s):
    """HTML or JATS as plain text with paragraphs, without a leading 'Abstract'."""
    s = str(s or '')
    if re.search(r'&(?:lt|amp|#)', s):
        s = html.unescape(s)
    s = re.sub(r'(?is)<(script|style)\b.*?</\1>', ' ', s)
    s = re.sub(r'(?i)<(?:/(?:jats:)?p|/(?:jats:)?title|/div|/h\d|br\s*/?|/li)\s*>', '\n\n', s)
    s = html.unescape(re.sub(r'<[a-zA-Z/!][^<>]*>', '', s))
    s = unicodedata.normalize('NFC', s.replace('\u00a0', ' ').replace('\u00ad', ''))
    s = re.sub(r'(?<!\w)(Background|Objectives?|Aims?|Purpose|Methods?|Methodology/Principal Findings|Results?|Findings|Conclusions?|'
               r'Conclusions?/Significance|Significance|Introduction)(?=[A-Z][a-z]* )', r'\1: ', s)
    paras = [re.sub(r'\s+', ' ', x).strip() for x in re.split(r'\n\s*\n', s)]
    paras = [x for x in paras if x and not re.fullmatch(r'(?i)(abstract|summary|resumo|r[ée]sum[ée]|resumen|description)[.:]?', x)]
    return re.sub(r'(?i)^(abstract|resumo|resumen)\s*(?:[.:—–-]+\s*|(?=[A-Z]))', '', '\n\n'.join(paras)).strip()


def usable(s, least=MIN):
    return least <= len(s) <= MAX and not re.search(r'(?:\.\.\.|…|\[…\]|\bmore)\s*$', s) \
        and not re.search(r'(?i)no abstract (?:is )?available|enable javascript|enable cookies|access denied|captcha', s)


class _Page(HTMLParser):
    """Abstract named by a page's metadata, or shown in an element called 'abstract'."""
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}
    SKIP = {'script', 'style', 'button', 'nav', 'h1', 'h2', 'h3', 'h4', 'figure', 'svg', 'template'}
    BLOCK = {'section', 'div', 'blockquote', 'article', 'p', 'span', 'td'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.ld, self.blocks = {}, [], []
        self.stack, self.start, self.buf, self.skip, self.in_ld = [], None, [], None, False

    def handle_starttag(self, tag, attrs):
        a = {k: v or '' for k, v in attrs}
        if tag == 'meta':
            k, v = (a.get('name') or a.get('property') or '').lower(), a.get('content', '')
            if k and v and len(v) > len(self.meta.get(k, '')):
                self.meta[k] = v
        if tag in self.VOID:
            if tag == 'br' and self.start is not None:
                self.buf.append('\n')
            return
        self.stack.append(tag)
        if tag == 'script':
            self.in_ld = 'ld+json' in a.get('type', '')
            if self.in_ld:
                self.ld.append('')
        if self.start is None:
            name = f"{a.get('id', '')} {a.get('class', '')} {a.get('itemprop', '')}".lower()
            if tag in self.BLOCK and re.search(r'(?:^|[\s_-])(?:abstract|abs1-content|abstracts?text|abstractsection|abstract-?content)(?:$|[\s_-])', name) \
                    and not re.search(r'nav|link|button|tab-|toggle|graphical', name):
                self.start, self.buf = len(self.stack), []
        elif tag in self.SKIP and self.skip is None:
            self.skip = len(self.stack)
        elif tag in ('p', 'div', 'section', 'li'):
            self.buf.append('\n\n')

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        while self.stack:
            t = self.stack.pop()
            if self.skip is not None and len(self.stack) < self.skip:
                self.skip = None
            if self.start is not None and len(self.stack) < self.start:
                self.blocks.append(''.join(self.buf)); self.start = None
            if t == tag:
                break
        if tag == 'script':
            self.in_ld = False

    def handle_data(self, d):
        if self.in_ld:
            self.ld[-1] += d
        elif self.start is not None and self.skip is None:
            self.buf.append(d)


def _ld_abstracts(x):
    if isinstance(x, list):
        for y in x:
            yield from _ld_abstracts(y)
    elif isinstance(x, dict):
        if isinstance(x.get('abstract'), str):
            yield x['abstract']
        if re.search(r'Article|Chapter|Thesis|Report', str(x.get('@type'))) and isinstance(x.get('description'), str) and len(x['description']) > 400:
            yield x['description']
        for k in ('@graph', 'mainEntity'):
            yield from _ld_abstracts(x.get(k))


def from_html(page, title='', describe=False):
    """The abstract a web page gives for itself, or ''. describe: also accept the page's own short description."""
    p = _Page()
    try:
        p.feed(page); p.close()
    except Exception:       # broken markup: use what was read
        pass
    cands = [p.meta.get(k, '') for k in ('citation_abstract', 'dcterms.abstract', 'dc.description.abstract', 'eprints.abstract')] + p.blocks
    for raw in p.ld:
        try:
            cands += list(_ld_abstracts(json.loads(raw)))
        except ValueError:
            pass
    cands += [p.meta[k] for k in ('dc.description', 'dcterms.description') if len(p.meta.get(k, '')) > 400]
    for c in cands:
        s = plain(re.sub(r'\n\s*\n', '<br>', c))
        if usable(s):
            return s
    if describe:
        tw = {w for w in re.findall(r'\w{4,}', (title or '').lower())}
        for k in ('description', 'og:description', 'twitter:description'):
            s = plain(p.meta.get(k, ''))
            if usable(s, 80) and tw & set(re.findall(r'\w{4,}', s.lower())):
                return s
    return ''


# ---------------------------------------------------------------- the publisher's page
def _public(url):
    """Only ordinary web addresses on the public internet: a DOI may lead anywhere, but never into the home network."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ('http', 'https') or not u.hostname or (u.port or 443) not in (80, 443):
        return False
    try:
        found = socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM)
        return bool(found) and all(ipaddress.ip_address(a[4][0].split('%')[0]).is_global for a in found)
    except (OSError, ValueError):
        return False


class _Redirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 8

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _public(newurl):
            raise urllib.error.URLError('redirect to a non-public address')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def publisher_page(doi, ua):
    """The page doi.org leads to. A site that refuses automated visits is left alone."""
    url = 'https://doi.org/' + urllib.parse.quote(doi, safe='/')
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirect(), urllib.request.HTTPCookieProcessor())
    page = ''
    try:
        for _ in range(2):      # the second time for a page that only forwards to the real one
            if not _public(url):
                return ''
            with op.open(urllib.request.Request(url, headers={'User-Agent': ua, 'Accept': 'text/html'}), timeout=12) as r:
                if 'html' not in (r.headers.get('Content-Type') or ''):
                    return ''
                page = r.read(3_000_000).decode(r.headers.get_content_charset() or 'utf-8', 'replace')
                here = r.geturl()
            on = re.search(r"""(?i)<meta[^>]+http-equiv=["']?refresh["']?[^>]+content=["']\s*\d+\s*;\s*url=['"]?([^"'>]+)""", page[:20000])
            if not on or len(page) > 20000:
                break
            url = urllib.parse.urljoin(here, html.unescape(on.group(1).strip()))
        return page
    except Exception as e:
        log.info('publisher page for %s: %s', doi, e)
        return ''


# ---------------------------------------------------------------- by identifier
def _json(get, url, **kw):
    st, body = get(url, tries=1, **kw)
    if st != 200:
        return {}
    try:
        d = json.loads(body)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def by_doi(doi, get, ua, check=lambda s: True):
    """(abstract, where it came from) for a DOI. get: importer.http_get. check: does the text belong to the document?"""
    q = urllib.parse.quote(doi, safe='/')

    def crossref():
        return plain((_json(get, f'https://api.crossref.org/works/{q}').get('message') or {}).get('abstract'))

    def publisher():
        return from_html(publisher_page(doi, ua))

    def datacite():
        a = (_json(get, f'https://api.datacite.org/dois/{q}').get('data') or {}).get('attributes') or {}
        return next((plain(d.get('description')) for d in a.get('descriptions') or [] if d.get('descriptionType') == 'Abstract'), '')

    def openalex():
        idx = _json(get, f'https://api.openalex.org/works/doi:{q}?select=abstract_inverted_index').get('abstract_inverted_index') or {}
        return plain(' '.join(w for _, w in sorted((i, w) for w, at in idx.items() for i in at)))

    def europepmc():
        d = _json(get, 'https://www.ebi.ac.uk/europepmc/webservices/rest/search?resultType=core&format=json&query='
                  + urllib.parse.quote(f'DOI:"{doi}"', safe=''))
        rows = (d.get('resultList') or {}).get('result') or []
        return next((plain(r.get('abstractText')) for r in rows if (r.get('doi') or '').lower() == doi.lower()), '')

    for fn, name in ((crossref, 'Crossref'), (publisher, "the publisher's page"), (datacite, 'DataCite'),
                     (openalex, 'OpenAlex'), (europepmc, 'Europe PMC')):
        try:
            s = fn()
        except Exception as e:      # an odd answer from one place must not stop the import
            log.info('abstract for %s from %s: %s', doi, name, e); continue
        if usable(s) and check(s):
            return s, name
    return '', ''


def by_isbn(isbn, get):
    """(description, where it came from) for a book."""
    def text(d):
        d = d.get('description')
        return plain(d.get('value') if isinstance(d, dict) else d)

    def openlibrary():
        ed = _json(get, f'https://openlibrary.org/api/books?bibkeys=ISBN:{isbn}&format=json&jscmd=details').get(f'ISBN:{isbn}', {}).get('details') or {}
        s = text(ed)
        key = ((ed.get('works') or [{}])[0] or {}).get('key', '')
        if not usable(s, 120) and re.fullmatch(r'/works/OL\d+W', key):
            s = text(_json(get, f'https://openlibrary.org{key}.json'))
        return re.split(r'\n\s*(?:-{3,}|\(?\[?source)', s, flags=re.I)[0].strip()

    def google():
        for it in _json(get, f'https://www.googleapis.com/books/v1/volumes?q=isbn:{isbn}', delay=1.0).get('items') or []:
            v = it.get('volumeInfo') or {}
            if isbn in [x.get('identifier') for x in v.get('industryIdentifiers') or []]:
                return plain(v.get('description'))
        return ''

    for fn, name in ((openlibrary, 'Open Library'), (google, 'Google Books')):
        try:
            s = fn()
        except Exception as e:
            log.info('description for %s from %s: %s', isbn, name, e); continue
        if usable(s, 120):
            return s, name
    return '', ''


def belongs(s, text, sure=True):
    """An abstract found online shares most of its words with the document. sure: the identifier is known to be the
    document's own, so a text too short to compare is accepted."""
    have = set(re.findall(r'\w{5,}', (text or '').lower()))
    if len(have) < 400:
        return sure
    want = set(re.findall(r'\w{5,}', s.lower()))
    return not want or len(want & have) / len(want) >= (.5 if sure else .75)
