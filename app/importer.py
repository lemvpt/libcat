"""Importing new files. Uploads, the _IMPORT folder and unlinked files become records that wait for approval
(visibility 'pending': invisible to readers, left out of lists and counts). A background worker analyses one
file at a time: file type, checksum and repeats, text (PDF text layer, OCR for scans), EPUB metadata, DOI and
ISBN lookups, file-name conventions, series, themes, tags, subject area and whether the file looks personal.
Approving moves the file into its subject folder under the standard name.

Only DOIs and ISBNs (and a reference, EAN or ASIN you paste into "Fill from reference") are sent outside, to Crossref,
Open Library and Google Books, and for summaries (see summary.py) also to doi.org and the publisher's page it leads
to, DataCite, OpenAlex and Europe PMC, with a generic User-Agent."""
import hashlib, json, logging, os, re, shutil, subprocess, tempfile, threading, time, unicodedata
import urllib.error, urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from difflib import SequenceMatcher
from . import config, db, files, jobs, summary, tools
from .db import jl

log = logging.getLogger('ler.import')
STAGE = files.STAGE
_folder_lock = threading.Lock()      # one at a time registers files found in the import folder
ALLOWED = {'pdf', 'epub', 'mobi', 'azw', 'azw3', 'fb2', 'djvu', 'cbz', 'cbr', 'txt', 'rtf', 'doc', 'docx', 'odt', 'ppt',
           'pptx', 'html', 'htm', 'jpg', 'jpeg', 'png', 'tif', 'tiff', 'mp3', 'm4a', 'm4b'}
UA = 'libcat/1.0 (personal library catalogue; python-urllib)'
DOI_RE = re.compile(r'\b(10\.\d{4,9}/[^\s"<>()\[\]{}]+[^\s"<>()\[\]{}.,;:])', re.I)
ISBN_RE = re.compile(r'ISBN(?:-1[03])?[:\s]*((?:97[89][\s-]?)?(?:\d[\s-]?){9}[\dXx])', re.I)
CONVENTION = re.compile(r'^(?P<a>[^-]+?) - (?P<y>\d{4}|n\.d\.) - (?P<t>.+)$')
PERSONAL = re.compile(r'\b(fatura|factura|invoice|recibo|receipt|certificad[oa]|certificate|declara[çc][ãa]o|curriculum|'
                      r'iban|nif|passport|passaporte|cart[ãa]o de cidad[ãa]o|vacina|vaccination|contrato de|payslip|'
                      r'boletim|extrato|bank statement)\b', re.I)
TYPE_FROM_CROSSREF = {'journal-article': 'article-journal', 'proceedings-article': 'paper-conference', 'book-chapter': 'chapter',
                      'book': 'book', 'monograph': 'book', 'reference-book': 'book', 'edited-book': 'book-edited',
                      'dissertation': 'thesis', 'report': 'report', 'proceedings': 'proceedings', 'standard': 'standard'}
_lock = threading.Lock()
_wake = threading.Event()
_thread = None
_langs = None


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def norm(s):
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', ' ', s).strip()


def words(s):
    return [w for w in norm(s).split() if len(w) >= 4]


# ---------------------------------------------------------------- identifiers
def isbn_ok(s):
    s = re.sub(r'[^0-9X]', '', (s or '').upper())
    if len(s) == 10 and s[:9].isdigit():
        return s if sum((10 - i) * (10 if c == 'X' else int(c)) for i, c in enumerate(s)) % 11 == 0 else None
    if len(s) == 13 and s.isdigit() and s[:3] in ('978', '979'):
        return s if sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(s)) % 10 == 0 else None
    return None


def isbn13(s):
    if len(s) == 13:
        return s
    core = '978' + s[:9]
    return core + str((10 - sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(core)) % 10) % 10)


def ean_ok(s):
    """A barcode number (EAN-13, or UPC with 12 digits) as 13 digits, without its 2 or 5 digit supplement."""
    s = re.sub(r'[\s-]', '', s or '')
    if not s.isascii() or not s.isdigit():
        return None
    s = {12: '0' + s, 17: '0' + s[:12], 15: s[:13], 18: s[:13]}.get(len(s), s)
    return s if len(s) == 13 and sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(s)) % 10 == 0 else None


def ean_issn(ean):
    """The ISSN inside a magazine's barcode (977...)."""
    core = ean[3:10]
    k = -sum(int(c) * (8 - i) for i, c in enumerate(core)) % 11
    return f"{core[:4]}-{core[4:]}{'X' if k == 10 else k}"


def find_dois(text):
    out = []
    for m in DOI_RE.finditer(text or ''):
        d = m.group(1).rstrip('.').lower()
        if d not in out:
            out.append(d)
    return out


def find_isbns(text):
    out = []
    for m in ISBN_RE.finditer(text or ''):
        v = isbn_ok(m.group(1))
        if v and isbn13(v) not in out:
            out.append(isbn13(v))
    return out


# ---------------------------------------------------------------- web lookups (identifiers only), cached
_last = {}


def http_get(url, delay=0.3, tries=3):
    con = db.get()
    row = con.execute('SELECT status, body FROM http_cache WHERE url=?', (url,)).fetchone()
    if row:
        return row[0], row[1]
    host = urllib.parse.urlparse(url).netloc
    for attempt in range(tries):
        wait = _last.get(host, 0) + delay - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=20) as r:
                status, body = r.status, r.read(2_000_000).decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            status, body = e.code, ''
            if e.code in (429, 503):
                time.sleep(3 * (attempt + 1) if attempt + 1 < tries else 0); continue
        except Exception:
            time.sleep(2 * (attempt + 1) if attempt + 1 < tries else 0); continue
        if status in (200, 404):
            with db.tx() as c:
                c.execute('INSERT OR REPLACE INTO http_cache VALUES (?,?,?,?)', (url, status, body, now()))
        return status, body
    return 0, ''


def _name(p):
    if p.get('family'):
        return f"{p['family']}, {p['given']}" if p.get('given') else p['family']
    return p.get('literal') or p.get('name') or ''


def _person(n):
    n = re.sub(r'\s+', ' ', (n or '').strip())
    if not n or ',' in n:
        return n
    parts = n.split()
    return f"{parts[-1]}, {' '.join(parts[:-1])}" if len(parts) > 1 else n


def _year(s):
    m = re.search(r'\b(1[5-9]\d\d|20\d\d)\b', str(s or ''))
    return int(m.group(1)) if m else None


def from_crossref(m):
    first = lambda k: (m.get(k) or [None])[0]
    issued = (m.get('issued') or m.get('published-print') or m.get('published-online') or {}).get('date-parts', [[None]])[0]
    authors = [_name(p) for p in m.get('author', [])]
    editors = [_name(p) for p in m.get('editor', [])]
    t = TYPE_FROM_CROSSREF.get(m.get('type'), 'other')
    if t == 'book' and not authors and editors:
        t = 'book-edited'
    isbn = next((isbn_ok(x) for x in m.get('ISBN', []) if isbn_ok(x)), None)
    return {k: v for k, v in dict(
        type=t, title=first('title'), subtitle=first('subtitle'), authors=authors or editors, editors_only=int(not authors and bool(editors)),
        year=issued[0] if issued and issued[0] else None, publisher=m.get('publisher'), container=first('container-title'),
        volume=m.get('volume'), doi=(m.get('DOI') or '').lower(), isbn=isbn and isbn13(isbn), language=m.get('language'),
        subjects=m.get('subject') or []).items() if v}


def lookup_doi(doi):
    st, body = http_get('https://api.crossref.org/works/' + urllib.parse.quote(doi, safe='/'))
    if st != 200:
        return None
    try:
        return from_crossref(json.loads(body)['message'])
    except (ValueError, KeyError):
        return None


def lookup_isbn(isbn):
    st, body = http_get(f'https://openlibrary.org/api/books?bibkeys=ISBN:{isbn}&format=json&jscmd=data')
    d = json.loads(body or '{}').get(f'ISBN:{isbn}') if st == 200 else None
    if d:
        return {k: v for k, v in dict(type='book', title=d.get('title'), subtitle=d.get('subtitle'),
                authors=[_person(a.get('name')) for a in d.get('authors', [])], year=_year(d.get('publish_date')),
                publisher=(d.get('publishers') or [{}])[0].get('name'), isbn=isbn,
                subjects=[s.get('name') for s in d.get('subjects', [])][:12]).items() if v}
    st, body = http_get(f'https://www.googleapis.com/books/v1/volumes?q=isbn:{isbn}', delay=1.0)
    items = json.loads(body or '{}').get('items') if st == 200 else None
    if items:
        v = items[0].get('volumeInfo', {})
        return {k: x for k, x in dict(type='book', title=v.get('title'), subtitle=v.get('subtitle'),
                authors=[_person(a) for a in v.get('authors', [])], year=_year(v.get('publishedDate')),
                publisher=v.get('publisher'), isbn=isbn, language=(v.get('language') or '')[:2],
                subjects=v.get('categories') or []).items() if x}
    return None


def lookup_issn(issn):
    """A magazine or journal by ISSN: Crossref, then Wikidata."""
    st, body = http_get(f'https://api.crossref.org/journals/{issn}')
    m = json.loads(body or '{}').get('message') or {} if st == 200 else {}
    if m.get('title'):
        return {k: v for k, v in dict(title=m['title'], publisher=m.get('publisher')).items() if v}, 'Crossref'
    api = 'https://www.wikidata.org/w/api.php?format=json&action='
    st, body = http_get(f'{api}query&list=search&srlimit=1&srsearch=haswbstatement:P236={issn}')
    hit = (json.loads(body or '{}').get('query', {}).get('search') or [{}])[0].get('title') if st == 200 else None
    if hit:
        st, body = http_get(f'{api}wbgetentities&props=labels&ids={hit}')
        labels = (json.loads(body or '{}').get('entities', {}).get(hit) or {}).get('labels') or {} if st == 200 else {}
        name = next((labels[k]['value'] for k in ('mul', 'en', 'pt', *labels) if k in labels), None)
        if name:
            return {'title': name}, 'Wikidata'
    return None, ''


def lookup_ean(ean):
    """EAN -> (fields, source) or (None, reason). A book's EAN is its ISBN, a magazine's holds its ISSN; anything
    else (comics, discs) and what those do not know is looked up as a product."""
    what = f'EAN {ean}'
    if isbn_ok(ean) and not ean.startswith('9790'):       # 979-0 is printed music
        r = lookup_isbn(ean)
        if r:
            return r, f'Open Library / Google Books (ISBN {ean})'
        what = f'ISBN {ean}'
    elif ean.startswith('977'):
        r, name = lookup_issn(ean_issn(ean))
        if r:
            return r, f'{name} (ISSN {ean_issn(ean)}, from the EAN)'
        what += f' (ISSN {ean_issn(ean)})'
    st, body = http_get(f'https://api.upcitemdb.com/prod/trial/lookup?upc={ean}', delay=1.0)
    if st not in (200, 400, 404):
        return None, f'{what} not found; the product database did not answer, try again later'
    item = (json.loads(body or '{}').get('items') or [{}])[0] if st == 200 else {}
    if item.get('title'):
        r = {'title': item['title'].strip()}
        if 'comic' in (item.get('category') or '').lower():
            r['type'] = 'comic'
        if isbn_ok(ean) and not ean.startswith('9790'):
            r['isbn'] = ean
        return r, f'UPCitemdb (EAN {ean}): a shop title, check it'
    return None, f'{what} not found'


ASIN = r'B\d[0-9A-Z]{8}'
AMAZON_URL = re.compile(r'(?:amazon|audible)\.[a-z.]+/(?:\S*?/)?(' + ASIN + r'|\d{9}[\dX])(?=[/?#&\s]|$)')
AUDIBLE = ('com', 'co.uk', 'fr', 'de', 'es')
LANGS = {'english': 'en', 'portuguese': 'pt', 'spanish': 'es', 'french': 'fr', 'german': 'de', 'italian': 'it'}


def lookup_asin(asin):
    """Amazon's own number (Kindle and Audible editions; a printed book's is its ISBN-10) -> (fields, source) or (None, reason).
    Amazon's pages refuse automated visits, so they are never asked."""
    def ask(url):
        st, body = http_get(url)
        try:
            return json.loads(body) if st == 200 else None
        except ValueError:
            return None

    def audible(site):
        p = (ask(f'https://api.audible.{site}/1.0/catalog/products/{asin}?response_groups=product_desc,contributors,'
                 'product_attrs,product_extended_attrs') or {}).get('product') or {}
        about = summary.plain(p.get('publisher_summary'))
        return p.get('title') and dict(type='audiobook', title=p['title'], subtitle=p.get('subtitle'),
            authors=[_person(a.get('name')) for a in p.get('authors') or []], year=_year(p.get('release_date')),
            publisher=p.get('publisher_name'), language=LANGS.get((p.get('language') or '').lower()),
            summary=about if summary.usable(about, 120) else '')

    def openlibrary():
        d = ((ask(f'https://openlibrary.org/search.json?q=id_amazon:{asin}&limit=1&fields=key,title,author_name,editions,'
                  'editions.key,editions.title') or {}).get('docs') or [None])[0]
        if not d:
            return None
        key = ((d.get('editions') or {}).get('docs') or [{}])[0].get('key', '')
        ed = ask(f'https://openlibrary.org{key}.json') or {} if re.fullmatch(r'/books/OL\d+M', key) else {}
        return dict(type='book', title=ed.get('title') or d.get('title'), subtitle=ed.get('subtitle'),
                    authors=[_person(a) for a in d.get('author_name') or []], year=_year(ed.get('publish_date')),
                    publisher=(ed.get('publishers') or [None])[0])

    def goodreads():
        d = ask(f'https://www.goodreads.com/book/auto_complete?format=json&q={asin}')
        if not d:
            return None
        title, _, sub = (d[0].get('bookTitleBare') or d[0].get('title') or '').partition(': ')
        return title and dict(type='book', title=title, subtitle=sub, authors=[_person((d[0].get('author') or {}).get('name'))])

    for name, fn in (('Audible', lambda: audible(AUDIBLE[0])), ('Open Library', openlibrary), ('Goodreads', goodreads),
                     *(('Audible', lambda s=s: audible(s)) for s in AUDIBLE[1:])):
        r = fn()
        if r:
            return {k: v for k, v in r.items() if v and v != ['']}, f'{name} (ASIN {asin})'
    return None, f'ASIN {asin} not found at Audible, Open Library or Goodreads'


def match_score(meta, evidence):
    """Share of the candidate's title words found in the document's own text (and a bonus for an author)."""
    tw = set(words((meta.get('title') or '') + ' ' + (meta.get('subtitle') or '')))
    if not tw:
        return 0.0
    s = sum(1 for w in tw if w in evidence) / len(tw)
    fams = [norm(a.split(',')[0]) for a in meta.get('authors', [])]
    if any(f and all(p in evidence or len(p) < 4 for p in f.split()) for f in fams):
        s += 0.15
    return min(s, 1.0)


def parse_apa(ref):
    """Rough parse of an APA 7 reference: Authors (Year). Title. Publisher / Journal, vol(issue), pages."""
    ref = re.sub(r'\s+', ' ', ref or '').strip()
    out = {}
    m = re.match(r'^(?P<a>.+?)\s*\((?P<y>\d{4}|n\.d\.)[^)]*\)\.\s*(?P<rest>.+)$', ref)
    if not m:
        return out
    a = m.group('a').replace('&', ',').replace('…', ',')
    out['editors_only'] = int(bool(re.search(r'\((Eds?)\.\)', a)))
    a = re.sub(r'\((Eds?)\.\)', '', a)
    names, parts = [], [p.strip() for p in a.split(',') if p.strip()]
    i = 0
    while i < len(parts):
        if i + 1 < len(parts) and re.fullmatch(r'(?:[A-ZÀ-Ý][a-zà-ÿ]*\.?[\s-]*)+', parts[i + 1]):
            names.append(f'{parts[i]}, {parts[i + 1]}'); i += 2
        else:
            names.append(parts[i]); i += 1
    out['authors'] = names
    out['year'] = search_int(m.group('y'))
    rest = m.group('rest')
    tm = re.match(r'^(?P<t>.+?[.?!])\s+(?P<tail>.*)$', rest)
    title, tail = (tm.group('t'), tm.group('tail')) if tm else (rest, '')
    title = title.rstrip('.')
    if ': ' in title:
        title, sub = title.split(': ', 1); out['subtitle'] = sub
    out['title'] = title
    tail = re.sub(r'https?://\S+', '', tail).strip(' .')
    jm = re.match(r'^(?P<j>[^,]+), (?P<v>\d+)(?:\(\d+\))?', tail)
    if jm:
        out['container'], out['volume'], out['type'] = jm.group('j'), jm.group('v'), 'article-journal'
    elif tail:
        out['publisher'], out['type'] = tail.split('.')[0], 'book'
    return {k: v for k, v in out.items() if v not in (None, '', [])}


def search_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def lookup_reference(ref):
    """DOI, ISBN, EAN, ASIN (or its Amazon link) or a pasted reference -> (fields, source) or (None, reason)."""
    ref = (ref or '').strip()
    if not ref:
        return None, 'nothing to look up'
    dois = find_dois(ref)
    if dois:
        r = lookup_doi(dois[0])
        return (r, f'Crossref (DOI {dois[0]})') if r else (None, f'DOI {dois[0]} not found at Crossref')
    link = AMAZON_URL.search(ref)
    bare = link.group(1) if link else re.sub(r'[\s-]', '', ref)
    asin = re.fullmatch(rf'(?:ASIN:?)?({ASIN})', bare.upper())
    if asin:
        return lookup_asin(asin.group(1))
    code = re.sub(r'(?i)^(?:ISBN|EAN|GTIN|UPC|ASIN)(?:1[03](?=:|\d{12}|\d{9}[\dX]$))?:?', '', bare)
    if re.fullmatch(r'\d{9}[\dXx]|\d{12,18}', code):
        v = isbn_ok(code)
        ean = isbn13(v) if v else ean_ok(code)
        return lookup_ean(ean) if ean else (None, f'{code} is not a valid ISBN or EAN: check the digits')
    parsed = parse_apa(ref)
    st, body = http_get('https://api.crossref.org/works?rows=3&query.bibliographic=' + urllib.parse.quote(ref[:400]))
    if st == 200 and parsed.get('title'):
        try:
            items = json.loads(body)['message']['items']
        except (ValueError, KeyError):
            items = []
        for it in items:
            cand = from_crossref(it)
            same = SequenceMatcher(None, norm(cand.get('title', '')), norm(parsed['title'])).ratio()
            if same >= 0.85 and (not parsed.get('year') or cand.get('year') == parsed['year']):
                return cand, 'Crossref (matched the reference)'
    if parsed.get('title'):
        return parsed, 'the pasted reference'
    return None, 'could not read the reference'


# ---------------------------------------------------------------- file analysis
def sniff(p):
    try:
        with open(p, 'rb') as fh:
            head = fh.read(4096)
    except OSError:
        return 'unreadable'
    if b'%PDF-' in head[:1024]:
        return 'pdf'
    if head.startswith(b'PK\x03\x04'):
        try:
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
                if 'mimetype' in names and z.read('mimetype').strip() == b'application/epub+zip':
                    return 'epub'
                if 'word/document.xml' in names:
                    return 'docx'
                if 'ppt/presentation.xml' in names:
                    return 'pptx'
                if 'content.xml' in names:
                    return 'odt'
                if names and all(n.endswith('/') or n.lower().endswith(files.IMG_EXT + ('.xml', '.txt', '.nfo', '.db'))
                                 for n in names):
                    return 'cbz'
                return 'zip'
        except (zipfile.BadZipFile, OSError):
            return 'broken'
    if head.startswith(b'Rar!'):
        return 'cbr'
    if head.startswith(b'AT&TFORM'):
        return 'djvu'
    if head[60:68] in (b'BOOKMOBI', b'TEXtREAd'):
        return 'mobi'
    if head.startswith(b'\xd0\xcf\x11\xe0'):
        return 'ole'
    if head.startswith(b'{\\rtf'):
        return 'rtf'
    if head.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if head.startswith(b'\x89PNG'):
        return 'png'
    if head[:4] in (b'II*\x00', b'MM\x00*'):
        return 'tiff'
    if head.startswith(b'ID3') or head[:2] in (b'\xff\xfb', b'\xff\xf3'):
        return 'mp3'
    if head[4:8] == b'ftyp':
        return 'm4a'
    if head.startswith((b'MZ', b'\x7fELF', b'\xcf\xfa\xed\xfe', b'#!')):
        return 'program'
    return None


COMPATIBLE = {'pdf': {'pdf'}, 'epub': {'epub'}, 'cbz': {'cbz', 'zip'}, 'cbr': {'cbr', 'cbz'}, 'djvu': {'djvu'},
              'mobi': {'mobi'}, 'azw': {'mobi'}, 'azw3': {'mobi'}, 'doc': {'ole', 'rtf'}, 'ppt': {'ole'}, 'docx': {'docx'},
              'pptx': {'pptx'}, 'odt': {'odt'}, 'rtf': {'rtf'}, 'jpg': {'jpg'}, 'jpeg': {'jpg'}, 'png': {'png'},
              'tif': {'tiff'}, 'tiff': {'tiff'}, 'mp3': {'mp3'}, 'm4a': {'m4a'}, 'm4b': {'m4a'}}


def sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def run(cmd, timeout=120):
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout).stdout.decode('utf-8', 'replace')
    except Exception:
        return ''


def pdf_info(p):
    m = {}
    for line in run(['pdfinfo', str(p)], 30).splitlines():
        if ':' in line:
            k, v = line.split(':', 1); m[k.strip()] = v.strip()
    return m


def ocr_langs():
    global _langs
    if _langs is None:
        have = set(run(['tesseract', '--list-langs'], 20).split()) if shutil.which('tesseract') else set()
        _langs = '+'.join(x for x in ('eng', 'por') if x in have)
    return _langs


def ocr_pdf(p, pages=6):
    """OCR the first pages of a scanned PDF (identification and search only; the file is not changed)."""
    langs = ocr_langs()
    if not langs:
        return ''
    config.TMP_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    with tempfile.TemporaryDirectory(dir=config.TMP_DIR) as td:
        run(['pdftoppm', '-f', '1', '-l', str(pages), '-r', '200', '-gray', '-png', str(p), os.path.join(td, 'p')], 300)
        for i, name in enumerate(sorted(os.listdir(td)), 1):
            txt = run(['tesseract', os.path.join(td, name), '-', '-l', langs, '--psm', '3'], 180)
            out.append(f'[p{i}] {txt.strip()}')
    return '\n'.join(out)


def epub_meta(p):
    out = {}
    try:
        with zipfile.ZipFile(p) as z:
            cont = ET.fromstring(z.read('META-INF/container.xml'))
            opf_path = cont.find('.//{*}rootfile').get('full-path')
            opf = ET.fromstring(z.read(opf_path))
            md = opf.find('{*}metadata')
            if md is None:
                return out
            dc = lambda tag: [files.nfc((e.text or '').strip()) for e in md.findall('{http://purl.org/dc/elements/1.1/}' + tag) if (e.text or '').strip()]
            creators, editors = [], []
            for e in md.findall('{http://purl.org/dc/elements/1.1/}creator'):
                role = next((v for k, v in e.attrib.items() if k.endswith('role')), 'aut')
                if (e.text or '').strip():
                    (editors if role == 'edt' else creators).append(_person(e.text.strip()))
            ids = [e.text.strip() for e in md.findall('{http://purl.org/dc/elements/1.1/}identifier') if (e.text or '').strip()]
            metas = {m.get('name'): m.get('content') for m in md.findall('{*}meta') if m.get('name')}
            props = {m.get('property'): (m.text or '').strip() for m in md.findall('{*}meta') if m.get('property')}
            title = (dc('title') or [''])[0]
            out = dict(title=title, description=summary.plain(' '.join(dc('description'))), authors=creators or editors, editors_only=int(not creators and bool(editors)),
                       year=_year((dc('date') or [''])[0]), publisher=(dc('publisher') or [''])[0],
                       language=((dc('language') or [''])[0] or '')[:2].lower(), subjects=dc('subject')[:12],
                       isbn=next((isbn13(isbn_ok(i.split(':')[-1])) for i in ids if isbn_ok(i.split(':')[-1])), None),
                       series=metas.get('calibre:series') or props.get('belongs-to-collection'),
                       series_index=metas.get('calibre:series_index') or props.get('group-position'))
            htmls = [n for n in z.namelist() if n.lower().endswith(('.xhtml', '.html', '.htm'))]
            buf = [' '.join(dc('description'))]
            for n in htmls[:8]:
                buf.append(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', z.read(n).decode('utf-8', 'replace'))))
                if sum(map(len, buf)) > 30000:
                    break
            out['text'] = ' '.join(buf)[:30000]
    except Exception as e:      # broken or unusual EPUBs still import, with fewer details
        log.info('epub metadata %s: %s', p, e)
    return {k: v for k, v in out.items() if v not in (None, '', [])}


JUNK = re.compile(r'\s*(\((z-lib\.org|z-library|libgen[^)]*|ebook|pdf|epub|retail)\)|\[[^\]]*(libgen|z-lib|ebook|pdf)[^\]]*\]|'
                  r'\b(z-lib\.org|libgen\.\w+)\b|\s-\s?copy\b|\(\d\)$)', re.I)


def from_filename(name):
    stem = files.nfc(os.path.splitext(name)[0])
    m = CONVENTION.match(stem)
    if m:
        a = m.group('a').strip()
        ed = re.search(r'\s*\((Eds?)\.\)$', a)
        authors = [] if ' et al.' in a else [x.strip() for x in re.split(r' & ', a[:ed.start()] if ed else a) if x.strip()]
        title = m.group('t')
        sub = ''
        if ' - ' in title:
            title, sub = title.split(' - ', 1)
        return dict(authors=authors, editors_only=int(bool(ed)), year=search_int(m.group('y')), title=title.strip(),
                    subtitle=re.sub(r'\s*\[[^\]]+\]$', '', sub).strip()), True
    s = JUNK.sub('', stem).replace('_', ' ')
    s = re.sub(r'\s+', ' ', s).strip(' -.')
    year = None
    ym = re.search(r'[\(\[](1[5-9]\d\d|20\d\d)[\)\]]', s)
    if ym:
        year = int(ym.group(1)); s = (s[:ym.start()] + s[ym.end():]).strip(' -.')
    return {k: v for k, v in dict(title=s, year=year).items() if v}, False


GENERIC = re.compile(r'(?i)(download|scan|scanned|document|untitled|file|doc|img|image|ebook|book|paper|article|pdf|copy|new)?[\s_\-()\[\].\d]*')


def title_from_text(text):
    """The first page's most title-like line (a guess, for files named "download.pdf" and the like)."""
    page = re.split(r'\[p2\]', text or '')[0]
    lines = [re.sub(r'\s+', ' ', x).strip(' .‘’\'"') for x in page.splitlines()[:40]]
    lines = [x for x in lines if 3 <= len(x.split()) <= 16 and sum(ch.isalpha() for ch in x) > 0.8 * len(x.replace(' ', ''))]
    return max(lines[:12], key=len)[:200] if lines else None


SERIES_PATS = [
    re.compile(r'^(?P<s>.+?)\s*(?:#|n\.?[ºo°]\s*)(?P<n>\d+(?:\.\d+)?)\b', re.I),
    re.compile(r'^(?P<s>.+?)[\s,:(-]+(?:vol(?:ume)?\.?|book|tome|tomo|livro|part|parte)\s*(?P<n>\d+|[ivxlc]+)\b', re.I),
    re.compile(r'^(?P<s>.+?)\s+(?P<n>\d{2,3})(?:\s*\(\d{4}\))?$'),     # comics: "Saga 012 (2013)"
]


def series_guess(title, is_comic):
    for i, pat in enumerate(SERIES_PATS):
        if i == 2 and not is_comic:
            continue
        m = pat.match(title or '')
        if m and len(m.group('s').strip(' -,:(')) >= 3:
            n = m.group('n')
            if not n.isdigit() and re.fullmatch(r'[ivxlc]+', n, re.I):
                n = str(roman(n))
            return m.group('s').strip(' -,:('), n.lstrip('0') or '0'
    return None, None


def roman(s):
    vals = {'i': 1, 'v': 5, 'x': 10, 'l': 50, 'c': 100}
    s = s.lower(); total = 0
    for i, ch in enumerate(s):
        v = vals[ch]
        total += -v if i + 1 < len(s) and vals[s[i + 1]] > v else v
    return total


def match_series(con, name):
    if not name:
        return None
    n = norm(name)
    best = (0, None)
    for r in con.execute('SELECT id, name, kind FROM series'):
        sc = SequenceMatcher(None, n, norm(r['name'])).ratio()
        if sc > best[0]:
            best = (sc, r)
    return best[1] if best[0] >= 0.88 else None


def score_themes(con, form, texts):
    """Existing themes whose keyword lists match the record's keywords, subjects and title (same rule as Assign themes)."""
    hay = [t.lower() for t in texts if t]
    scored = []
    for t in con.execute('SELECT * FROM themes'):
        if t['form'] and t['form'] != form:
            continue
        sc = 0
        for k in jl(t['keywords']):
            exact = k.startswith('='); k = k.lstrip('=').lower().strip()
            if not k:
                continue
            if k in hay:
                sc += 2
            elif not exact and len(k) > 3 and any(re.search(r'\b' + re.escape(k) + r'\b', x) for x in hay):
                sc += 1
        if sc >= 2:
            scored.append((sc, t['id']))
    scored.sort(reverse=True)
    return [(tid, sc) for sc, tid in scored[:3]]


def area_for(con, theme_ids, form, typ, personal):
    if personal:
        return '90'
    if typ == 'comic':
        return '11'
    if typ == 'audiobook':
        return '20'
    if typ == 'thesis':
        return '09'
    if form == 'fiction':
        return '10'
    if not theme_ids:
        return None
    q = ','.join('?' * len(theme_ids))
    r = con.execute(f'''SELECT w.area, count(*) n FROM works w JOIN work_themes wt ON wt.work_id=w.id
                        WHERE wt.theme_id IN ({q}) AND w.area IS NOT NULL AND w.visibility<>'pending' AND w.area<>'90'
                        GROUP BY w.area ORDER BY n DESC LIMIT 1''', theme_ids).fetchone()
    return r['area'] if r else None


def similar_records(con, wid, meta):
    """Existing records that are probably the same work: same DOI/ISBN, or nearly the same title and author."""
    out = []
    if meta.get('doi'):
        out += [(r['id'], 'same DOI') for r in con.execute("SELECT id FROM works WHERE lower(doi)=? AND id<>? AND visibility<>'pending'", (meta['doi'].lower(), wid))]
    if meta.get('isbn'):
        out += [(r['id'], 'same ISBN') for r in con.execute("SELECT id FROM works WHERE replace(isbn,'-','')=? AND id<>? AND visibility<>'pending'", (meta['isbn'], wid))]
    t = norm(meta.get('title'))
    if len(t) >= 8:
        fam = {norm(a.split(',')[0]) for a in meta.get('authors', []) if a}
        first = t.split()[0]
        for r in con.execute("SELECT id, title, authors FROM works WHERE id<>? AND visibility<>'pending' AND lower(title) LIKE ?",
                             (wid, f'%{first}%')):
            nums_a, nums_b = {n.lstrip('0') for n in re.findall(r'\d+', t)}, {n.lstrip('0') for n in re.findall(r'\d+', norm(r['title']))}
            if nums_a != nums_b:          # "Vol. 2" and "Vol. 3", issue #5 and #6: different works of a series
                continue
            if SequenceMatcher(None, t, norm(r['title'])).ratio() >= 0.9:
                theirs = {norm(a.split(',')[0]) for a in jl(r['authors'])}
                if not fam or not theirs or fam & theirs:
                    out.append((r['id'], 'same title and author'))
    seen, res = set(), []
    for wid2, why in out:
        if wid2 not in seen:
            seen.add(wid2); res.append((wid2, why))
    return res[:5]


def published_summary(found, text):
    """(summary, where it came from) published for the DOI or ISBN of a looked-up reference."""
    s = ('', '')
    if found.get('doi'):
        s = summary.by_doi(found['doi'], http_get, UA, lambda s: summary.belongs(s, text))
    if not s[0] and found.get('isbn') and found.get('type') not in ('chapter', 'paper-conference', 'article-journal'):
        s = summary.by_isbn(found['isbn'], http_get)
    return s


def find_summary(con, p, ext, text, typ, found, dois, description=''):
    """(summary, where it came from): the document's own abstract, or the one published for its DOI or ISBN."""
    def own():
        if description and summary.usable(description, 120):
            return description, 'the EPUB'
        if ext in ('html', 'htm'):
            with open(p, 'rb') as fh:
                page = fh.read(3_000_000)
            m = re.search(rb'<meta[^>]+charset\s*=\s*["\']?([\w-]+)', page[:4096], re.I)
            try:
                page = page.decode(m.group(1).decode() if m else 'utf-8', 'replace')
            except LookupError:
                page = page.decode('utf-8', 'replace')
            t = re.search(r'(?is)<title[^>]*>(.*?)</title>', page)
            return summary.from_html(page, (found or {}).get('title') or (t.group(1) if t else ''), describe=True), 'the page'
        return (summary.from_text(text, con) if ext in ('pdf', 'txt') else ''), 'the file'

    def online():
        if found:
            return published_summary(found, text)
        if dois:       # not known at Crossref: only a text that clearly is this document's
            return summary.by_doi(dois[0], http_get, UA, lambda s: summary.belongs(s, text, sure=False))
        return '', ''

    # "Summary" inside a book is usually a chapter's, so a book's published description goes first
    for step in ((online, own) if typ.startswith('book') and not description else (own, online)):
        try:
            s, source = step()
        except Exception as e:          # never a reason to stop an import
            log.info('summary for %s: %s', p, e); continue
        if s:
            return s, source
    return '', ''


def analyse(imp):
    """Fill the pending record from everything the file and the identifiers say."""
    con = db.get()
    wid, fid = imp['work_id'], imp['file_id']
    f = con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
    p = files.abs_path(f['path'])
    warnings = []
    keep = json.loads(con.execute('SELECT details FROM imports WHERE id=?', (imp['id'],)).fetchone()[0] or '{}')
    details = {k: v for k, v in keep.items() if k in ('keep_place', 'attach_to', 'contributor')}     # choices made before the analysis
    ext = (f['ext'] or '').lower()
    kind = sniff(p)
    if kind in ('program', 'zip', 'broken', 'unreadable'):
        raise ValueError({'program': 'this is a program, not a document', 'zip': 'a zip archive that is not an EPUB or comic',
                          'broken': 'the file is damaged (not a valid archive)', 'unreadable': 'the file cannot be read'}[kind])
    if kind and ext in COMPATIBLE and kind not in COMPATIBLE[ext]:
        warnings.append(f'the content looks like {kind}, not {ext}')
    digest = sha256(p)
    with db.tx() as c:
        c.execute('UPDATE files SET sha256=? WHERE id=?', (digest, fid))
    for r in con.execute('''SELECT f.id, f.path, wf.work_id, w.visibility FROM files f LEFT JOIN work_files wf ON wf.file_id=f.id
                            LEFT JOIN works w ON w.id=wf.work_id WHERE f.sha256=? AND f.id<>?''', (digest, fid)):
        if r['visibility'] == 'pending':
            warnings.append(f'!same file as another import (record {r["work_id"]})')
        elif r['work_id']:
            warnings.append(f'!exact copy of a file in record {r["work_id"]}'); details.setdefault('dupe_of', r['work_id'])
        else:
            warnings.append(f'!exact copy of the unlinked file {r["path"]}')

    # text and embedded metadata
    text, meta_epub, meta_pdf = '', {}, {}
    if ext == 'pdf':
        info = pdf_info(p)
        text = run(['pdftotext', '-l', '10', '-q', str(p), '-'], 120)[:40000]
        if sum(ch.isalpha() for ch in text) < 300:
            o = ocr_pdf(p)
            if sum(ch.isalpha() for ch in o) > 100:
                text, details['ocr'] = o, True
            else:
                warnings.append('scanned PDF: no text found' + ('' if ocr_langs() else ' (OCR is not installed)'))
        t, a = info.get('Title', ''), info.get('Author', '')
        if t and len(t) > 3 and not re.search(r'microsoft|untitled|\.docx?$|\.pdf$|^document|^unknown|adobe|scan', t, re.I):
            meta_pdf['title'] = t
        if a and len(a) > 3 and re.fullmatch(r"[A-Za-zÀ-ÿ.,'’\- ;&]+", a) and not re.search(r'user|admin|owner|microsoft|unknown', a, re.I):
            meta_pdf['authors'] = [_person(x) for x in re.split(r';|&| and ', a) if x.strip()][:4]
    elif ext == 'epub':
        meta_epub = epub_meta(p)
        text = meta_epub.pop('text', '')
    elif ext in ('txt', 'html', 'htm'):
        try:
            text = p.read_text('utf-8', 'replace')[:30000]
        except OSError:
            pass
    if text:
        with db.tx() as c:
            c.execute('INSERT OR REPLACE INTO file_text(file_id,text) VALUES (?,?)', (fid, text[:20000]))
            c.execute('UPDATE files SET has_text=? WHERE id=?', (int(sum(ch.isalpha() for ch in text) > 300), fid))

    from_name, conventional = from_filename(imp['orig_name'] or f['name'])
    # A document's own DOI or ISBN is on its first pages (title, copyright page); identifiers further in are
    # mostly references to other works. EPUBs: the front matter only, and a found record must match the EPUB's title.
    head = text[:8000] if ext != 'epub' else text[:4000]
    own_title = meta_epub.get('title') or (from_name.get('title') if conventional else '')
    evidence = set(words(f"{imp['orig_name']} {own_title} {meta_pdf.get('title', '')} {head}"))
    title_words = set(words(own_title))

    def fits(r, need):
        if match_score(r, evidence) < need:
            return False
        if title_words:      # the file says what it is: the lookup must agree
            tw = set(words((r.get('title') or '') + ' ' + (r.get('subtitle') or '')))
            return bool(tw) and len(tw & title_words) / min(len(tw), len(title_words)) >= 0.6
        return True

    found, source = None, None
    dois = [] if ext == 'epub' else find_dois(head)
    isbns = ([meta_epub['isbn']] if meta_epub.get('isbn') else []) + find_isbns(head)
    looked = False
    for d in dois[:3]:
        looked = True
        r = lookup_doi(d)
        if r and fits(r, 0.6):
            found, source = r, 'Crossref'; break
    if not found:
        for i in list(dict.fromkeys(isbns))[:3]:
            looked = True
            r = lookup_isbn(i)
            if r and fits(r, 0.5):
                found, source = r, 'Open Library / Google Books'; break
    if looked and not found:
        warnings.append('an identifier was found but its lookup did not match the file (or the lookup failed)')

    # merge, most trusted first
    layers = [(found or {}, source), (meta_epub, 'EPUB metadata'), (from_name if conventional else {}, 'file name'),
              (meta_pdf, 'PDF properties'), ({} if conventional else from_name, 'file name')]
    meta = {}
    for layer, _src in layers:
        for k, v in layer.items():
            if v not in (None, '', []) and k not in meta:
                meta[k] = v
    if not found and not meta_epub.get('title') and not conventional and not meta_pdf.get('title') and GENERIC.fullmatch(from_name.get('title', '')):
        guess = title_from_text(text)
        if guess:
            meta['title'] = guess
            warnings.append('title guessed from the first page')
    conf = 0.9 if found else 0.75 if meta_epub.get('title') and meta_epub.get('authors') else 0.65 if conventional \
        else 0.45 if meta_pdf.get('title') else 0.25
    details['source'] = source or ('EPUB metadata' if meta_epub.get('title') else 'file name' if conventional else
                                    'PDF properties' if meta_pdf.get('title') else 'file name (guess)')
    details['ids'] = dict(dois=dois[:3], isbns=isbns[:3])

    # type and form
    typ = meta.get('type')
    if not typ:
        typ = 'comic' if ext in ('cbz', 'cbr') else 'audiobook' if ext in ('mp3', 'm4a', 'm4b') else \
              'book' if ext in ('epub', 'mobi', 'azw', 'azw3', 'fb2') or meta.get('isbn') else \
              'slides' if ext in ('ppt', 'pptx') else 'other'
    subjects = [s for s in meta.get('subjects', []) if isinstance(s, str)]
    fiction = typ == 'comic' or any(re.search(r'\b(fiction|novel|romance|fantasy|thriller|comics?|graphic novels?|poetry|ficção|romance)\b', s, re.I)
                                    and not re.search(r'non-?fiction|criticism|history of', s, re.I) for s in subjects)
    form = 'fiction' if fiction else 'non-fiction'
    if typ == 'book' and form == 'fiction':
        typ = 'fiction'
    personal = bool(PERSONAL.search(f"{imp['orig_name']} {text[:3000]}"))
    if personal:
        typ, form = 'personal', 'non-fiction'
        warnings.append('looks like a personal document: proposed as hidden')

    # keywords, themes, tags
    kws = []
    for s in subjects:
        for part in re.split(r'\s*(?:--|;|/|,)\s*', s):
            part = part.strip().lower()
            if 2 < len(part) <= 60 and part not in kws:
                kws.append(part)
    kws = kws[:10]
    texts = kws + [meta.get('title', ''), meta.get('subtitle', ''), meta.get('container', '')]
    themes = score_themes(con, form, texts)
    if not themes:
        warnings.append('no theme matched: choose one in the edit view')
    existing_tags = {r['name'].lower(): r['id'] for r in con.execute('SELECT id, name FROM tags')}
    hay = ' '.join(texts).lower()
    tag_ids = [tid for name, tid in existing_tags.items()
               if len(name) >= 5 and re.search(r'\b' + re.escape(name) + r'\b', hay)][:6]
    details['new_tags'] = [k for k in kws if k not in existing_tags and len(k) <= 40][:5]

    # series
    series_id, series_index, series_new = None, meta.get('series_index'), None
    sname = meta.get('series')
    if not sname:
        sname, idx = series_guess(meta.get('title', ''), True)
        series_index = series_index or idx
    if sname:
        s = match_series(con, sname)
        if s:
            series_id = s['id']
            if s['kind'] == 'comic' and typ in ('other', 'book', 'fiction'):
                typ, form = 'comic', 'fiction'
        elif meta.get('series') or typ == 'comic':
            series_new = sname
    if series_index:
        try:
            series_index = ('%g' % float(series_index))
        except ValueError:
            pass

    # a personal document gets no summary, and one already written is kept
    about = ''
    if not personal and not con.execute("SELECT 1 FROM works WHERE id=? AND coalesce(summary,'')<>''", (wid,)).fetchone():
        about, origin = find_summary(con, p, ext, text, typ, found, dois, meta_epub.get('description', ''))
        if about:
            details['summary'] = origin

    url = None
    if f['filetype'] == 'html':
        url = files.html_source(files.abs_path(f['path'])) or None
        if not url and not con.execute("SELECT 1 FROM works WHERE id=? AND coalesce(url,'')<>''", (wid,)).fetchone():
            warnings.append('no source address found in the page: add it as "Source link" in the edit view if you know it')
    area = area_for(con, [t for t, _ in themes], form, typ, personal)
    if not area:
        warnings.append('no subject area: it goes to "Unsorted" unless you choose one')
    if not meta.get('authors'):
        warnings.append('no author found')
    if not meta.get('year'):
        warnings.append('no year found')
    for wid2, why in similar_records(con, wid, meta):
        warnings.append(f'!probably the same work as record {wid2} ({why})')
        details.setdefault('dupe_of', wid2)

    with db.tx() as c:
        if series_new:
            c.execute("INSERT OR IGNORE INTO series(name,kind,source) VALUES (?,?,'import')", (series_new, 'series' if typ != 'comic' else 'comic'))
            series_id = c.execute('SELECT id FROM series WHERE name=?', (series_new,)).fetchone()[0]
        c.execute('''UPDATE works SET type=?, form=?, title=?, subtitle=?, authors=?, editors_only=?, year=?, publisher=?,
                     container=?, volume=?, doi=?, isbn=?, language=?, area=?, keywords=?, series_id=?, series_index=?,
                     url=coalesce(nullif(url,''), ?), summary=coalesce(nullif(summary,''), ?), vis_after=?, confidence=?, updated_at=? WHERE id=?''',
                  (typ, form, (meta.get('title') or f['name'])[:500], meta.get('subtitle'), json.dumps(meta.get('authors', []), ensure_ascii=False),
                   meta.get('editors_only', 0), meta.get('year'), meta.get('publisher'), meta.get('container'), meta.get('volume'),
                   meta.get('doi'), meta.get('isbn'), meta.get('language'), area, json.dumps(kws, ensure_ascii=False),
                   series_id, series_index if series_id else None, url, about or None, 'hidden' if personal else 'public', conf, now(), wid))
        c.execute("DELETE FROM work_themes WHERE work_id=? AND source='import'", (wid,))
        for tid, sc in themes:
            c.execute("INSERT OR IGNORE INTO work_themes(work_id,theme_id,score,source) VALUES (?,?,?,'import')", (wid, tid, sc))
        for tid in tag_ids:
            c.execute('INSERT OR IGNORE INTO work_tags(work_id,tag_id) VALUES (?,?)', (wid, tid))
        db.refresh_work_derived(c, wid)
        db.reindex(c, wid)
        c.execute("UPDATE imports SET state='ready', confidence=?, warnings=?, details=?, finished_at=?, message=NULL WHERE id=?",
                  (conf, json.dumps(warnings, ensure_ascii=False), json.dumps(details, ensure_ascii=False), now(), imp['id']))
    try:
        if f['filetype'] in ('pdf', 'epub', 'cbz', 'cbr', 'jpg', 'png'):
            files.make_cover(dict(con.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()))
    except Exception:
        pass


# ---------------------------------------------------------------- intake
def intake(rel, source, user, orig_name=None, details=None):
    """Make a pending record for a file (already in staging, the import folder, or an unlinked library file)."""
    con = db.get()
    fr = con.execute('SELECT * FROM files WHERE path=?', (rel,)).fetchone()
    fid = fr['id'] if fr else jobs.add_file_row(rel, con)
    con.commit()
    name = orig_name or os.path.basename(rel)
    title = os.path.splitext(name)[0]
    with db.tx() as c:
        wid = c.execute('''INSERT INTO works(citekey,type,title,authors,form,visibility,vis_after,needs_review,date_added,updated_at)
                           VALUES (?,?,?,?,?,'pending','public',0,?,?)''',
                        (f'imp{fid}', 'other', title[:500], '[]', 'non-fiction', now(), now())).lastrowid
        c.execute("INSERT INTO work_files(work_id,file_id,role) VALUES (?,?,'primary')", (wid, fid))
        db.refresh_work_derived(c, wid); db.reindex(c, wid)
        c.execute("INSERT INTO imports(work_id,file_id,source,state,orig_name,created_by,created_at,details) VALUES (?,?,?,'queued',?,?,?,?)",
                  (wid, fid, source, name, user, now(), json.dumps(details or {})))
    return wid


def new_in_folder():
    """Files in LIBRARY/_IMPORT that are not imported yet: (library-relative paths, names of a type not accepted)."""
    root = config.LIBRARY_ROOT / config.IMPORT_NAME
    known = {r[0] for r in db.get().execute('SELECT path FROM files WHERE path LIKE ?', (config.IMPORT_NAME + '/%',))}
    new, skipped = [], []
    for d, dirs, fs in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith('.')]
        for name in sorted(fs):
            if name.startswith('.') or name in ('Icon\r', 'Thumbs.db', 'desktop.ini'):
                continue
            rel = unicodedata.normalize('NFC', os.path.relpath(os.path.join(d, name), config.LIBRARY_ROOT))
            if rel in known:
                continue
            if os.path.splitext(name)[1].lstrip('.').lower() not in ALLOWED:
                skipped.append(name); continue
            new.append(rel)
    return new, skipped


def contribute(src, name, user):
    """A contributor's finished upload: into LIBRARY/_IMPORT as "<username> - <name>", then queued like the rest.
    The analysis gets the original name, so the prefix is not taken for an author."""
    root = config.LIBRARY_ROOT / config.IMPORT_NAME
    root.mkdir(exist_ok=True)
    prefix = re.sub(r'[\x00-\x1f/\\:*?"<>|]', '', user).strip(' .') or 'contributor'
    tmp = root / f'.{os.path.basename(os.path.dirname(src))}.part'      # hidden until whole: it may cross disks
    try:
        shutil.move(str(src), str(tmp))
        with _folder_lock:
            stem, ext = os.path.splitext(name)
            # file names are limited to 255 bytes; keep room for the prefix and a repeat number
            room = 240 - len(f'{prefix} - {ext}'.encode())
            stem = stem.encode()[:max(room, 20)].decode('utf-8', 'ignore').strip()
            dst = _unique(root / f'{prefix} - {stem}{ext}')
            os.rename(tmp, dst)
            rel = unicodedata.normalize('NFC', str(dst.relative_to(config.LIBRARY_ROOT)))
            wid = intake(rel, 'folder', user, name, {'contributor': user})
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    kick()
    return wid, dst.name


def scan_import_folder(user):
    """Queue the files in LIBRARY/_IMPORT that are not imported yet. Returns (queued, skipped names)."""
    root = config.LIBRARY_ROOT / config.IMPORT_NAME
    root.mkdir(exist_ok=True)
    with _folder_lock:
        new, skipped = new_in_folder()
        for rel in new:
            intake(rel, 'folder', user)
    kick()
    return len(new), skipped


# ---------------------------------------------------------------- approve, reject, attach
def _unique(dst):
    if not dst.exists():
        return dst
    for i in range(2, 100):
        cand = dst.with_name(f'{dst.stem} [{i}]{dst.suffix}')
        if not cand.exists():
            return cand
    raise FileExistsError(str(dst))


def _remove_staging_dir(rel):
    if rel.startswith(STAGE):
        d = config.STAGING_DIR / rel[len(STAGE):].split('/')[0]
        shutil.rmtree(d, ignore_errors=True)


def _move_into_library(f, folder, base):
    """Move a pending file to LIBRARY/folder/base.ext. Returns the new library-relative path."""
    src = files.abs_path(f['path'])
    ext = (f['ext'] or src.suffix.lstrip('.')).lower()
    dst = (config.LIBRARY_ROOT / folder / f'{base}.{ext}').resolve()
    if dst == src:
        return f['path']
    dst = _unique(dst)
    if config.LIBRARY_ROOT not in dst.parents:
        raise PermissionError('target outside the library')
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    if not f['path'].startswith(STAGE):
        files.prune_empty(src.parent)
    _remove_staging_dir(f['path'])
    return unicodedata.normalize('NFC', str(dst.relative_to(config.LIBRARY_ROOT)))


def target_folder(con, w):
    """The subject folder, or the folder that already holds the rest of the series (if they share one)."""
    if w['series_id']:
        dirs = {os.path.dirname(r[0]) for r in con.execute('''SELECT f.path FROM works x JOIN work_files wf ON wf.work_id=x.id
                    JOIN files f ON f.id=wf.file_id WHERE x.series_id=? AND x.id<>? AND x.visibility<>'pending' AND wf.role='primary'
                    AND f.missing=0''', (w['series_id'], w['id']))}
        if len(dirs) == 1 and dirs != {''}:
            return dirs.pop()
    return files.area_folder(w['area'])


def approve(imp):
    con = db.get()
    wid = imp['work_id']
    w = tools.work_row(con, wid)
    f = con.execute('SELECT * FROM files WHERE id=?', (imp['file_id'],)).fetchone()
    if imp['source'] == 'unlinked' and json.loads(imp['details'] or '{}').get('keep_place'):
        new = f['path']
    else:
        new = _move_into_library(f, target_folder(con, w), files.base_name(w, w['series_name']))
    with db.tx() as c:
        c.execute('UPDATE files SET path=?, name=?, missing=0 WHERE id=?', (new, os.path.basename(new), f['id']))
        c.execute("UPDATE works SET visibility=?, vis_after=NULL, needs_review=0, updated_at=? WHERE id=?",
                  (w['vis_after'] or 'public', now(), wid))
        c.execute("UPDATE work_themes SET source='keywords' WHERE work_id=? AND source='import'", (wid,))
        c.execute('DELETE FROM imports WHERE id=?', (imp['id'],))
        db.refresh_work_derived(c, wid); db.reindex(c, wid)
        c.execute('INSERT INTO audit(at,user,action,target,detail) VALUES (?,?,?,?,?)',
                  (now(), imp['actor'] or '', 'import-approve', f'work:{wid}', json.dumps({'file': new}, ensure_ascii=False)))


def _drop_record(c, wid, keep_file_row, fid):
    c.execute('DELETE FROM work_files WHERE work_id=?', (wid,))
    c.execute('DELETE FROM work_themes WHERE work_id=?', (wid,))
    c.execute('DELETE FROM work_tags WHERE work_id=?', (wid,))
    c.execute('DELETE FROM works_fts WHERE rowid=?', (wid,))
    sid = c.execute('SELECT series_id, cover FROM works WHERE id=?', (wid,)).fetchone()
    files.drop_own_cover(sid and sid[1])
    c.execute('DELETE FROM works WHERE id=?', (wid,))
    if sid and sid[0]:
        c.execute("DELETE FROM series WHERE id=? AND source='import' AND NOT EXISTS (SELECT 1 FROM works WHERE series_id=?)", (sid[0], sid[0]))
    if not keep_file_row:
        c.execute('DELETE FROM files WHERE id=?', (fid,)); c.execute('DELETE FROM file_text WHERE file_id=?', (fid,))


def reject(imp):
    """Uploads and import-folder files go to the BIN; an unlinked file stays where it is, unlinked again."""
    con = db.get()
    f = con.execute('SELECT * FROM files WHERE id=?', (imp['file_id'],)).fetchone()
    moved = None
    if f and imp['source'] != 'unlinked':
        src = files.abs_path(f['path'])
        if src.exists():
            dst = _unique(files.bin_dir() / 'rejected imports' / (imp['orig_name'] or src.name))
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst)); moved = str(dst)
            if not f['path'].startswith(STAGE):
                files.prune_empty(src.parent)
        _remove_staging_dir(f['path'])
    with db.tx() as c:
        if moved:
            c.execute('''INSERT INTO removed_files(path,name,sha256,size,date_added,reason,moved_to,removed_at)
                         VALUES (?,?,?,?,?,?,?,?)''', (f['path'], f['name'], f['sha256'], f['size'], f['date_added'], 'rejected import', moved, now()))
        _drop_record(c, imp['work_id'], imp['source'] == 'unlinked', imp['file_id'])
        c.execute('DELETE FROM imports WHERE id=?', (imp['id'],))
        c.execute('INSERT INTO audit(at,user,action,target,detail) VALUES (?,?,?,?,?)',
                  (now(), imp['actor'] or '', 'import-reject', f"work:{imp['work_id']}", imp['orig_name'] or ''))


def attach(imp):
    """Add the file to an existing record as another version, next to that record's main file."""
    con = db.get()
    target = json.loads(imp['details'] or '{}').get('attach_to')
    t = tools.work_row(con, target) if target else None
    if not t:
        raise ValueError('the record to attach to does not exist')
    f = con.execute('SELECT * FROM files WHERE id=?', (imp['file_id'],)).fetchone()
    main = con.execute("SELECT f.path FROM work_files wf JOIN files f ON f.id=wf.file_id WHERE wf.work_id=? ORDER BY wf.role='primary' DESC",
                       (target,)).fetchone()
    folder = os.path.dirname(main['path']) if main else files.area_folder(t['area'])
    new = f['path'] if imp['source'] == 'unlinked' else _move_into_library(f, folder, files.base_name(t, t['series_name']) + ' [alt]')
    with db.tx() as c:
        c.execute('UPDATE files SET path=?, name=? WHERE id=?', (new, os.path.basename(new), f['id']))
        c.execute("""UPDATE works SET summary=(SELECT summary FROM works WHERE id=?) WHERE id=? AND coalesce(summary,'')=''""",
                  (imp['work_id'], target))
        _drop_record(c, imp['work_id'], True, f['id'])
        c.execute("INSERT OR IGNORE INTO work_files(work_id,file_id,role) VALUES (?,?,'alternative')", (target, f['id']))
        files.fill_source(c, target)
        db.refresh_work_derived(c, target); db.reindex(c, target)
        c.execute('DELETE FROM imports WHERE id=?', (imp['id'],))
        c.execute('INSERT INTO audit(at,user,action,target,detail) VALUES (?,?,?,?,?)',
                  (now(), imp['actor'] or '', 'import-attach', f'work:{target}', new))


# ---------------------------------------------------------------- the worker
STEPS = {'queued': ('analysing', analyse), 'approve': ('approving', approve), 'reject': ('rejecting', reject),
         'attach': ('attaching', attach)}


def queue(import_ids, state, actor, details=None):
    """Ask the worker to analyse, approve, reject or attach. Returns how many rows accepted the request."""
    n = 0
    with db.tx() as c:
        for i in import_ids:
            if details:
                d = json.loads((c.execute('SELECT details FROM imports WHERE id=?', (i,)).fetchone() or ['{}'])[0] or '{}')
                d.update(details)
                c.execute('UPDATE imports SET details=? WHERE id=?', (json.dumps(d, ensure_ascii=False), i))
            ok = ('ready', 'error', 'refused') if state == 'reject' else ('ready', 'error', 'queued', 'refused') if state == 'queued' \
                else ('ready', 'error')
            n += c.execute(f"UPDATE imports SET state=?, message=?, created_by=coalesce(created_by,?) WHERE id=? AND state IN ({','.join('?' * len(ok))})",
                           (state, f'actor:{actor}', actor, i, *ok)).rowcount
    kick()
    return n


def _next(con):
    return con.execute(f"""SELECT * FROM imports WHERE state IN ({','.join('?' * len(STEPS))})
                           ORDER BY CASE state WHEN 'queued' THEN 1 ELSE 0 END, id LIMIT 1""", list(STEPS)).fetchone()


def _loop():
    con = db.get()
    while True:
        row = _next(con)
        if not row:
            _wake.clear()
            if _wake.wait(20) or _next(con):
                continue
            return
        busy, fn = STEPS[row['state']]
        imp = dict(row)
        imp['actor'] = (row['message'] or '')[6:] if (row['message'] or '').startswith('actor:') else row['created_by']
        with db.tx() as c:
            c.execute('UPDATE imports SET state=? WHERE id=?', (busy, row['id']))
        try:
            fn(imp)
        except ValueError as e:        # a file the analysis refuses (program, archive, damaged): it can only be rejected
            with db.tx() as c:
                c.execute("UPDATE imports SET state=?, message=? WHERE id=?",
                          ('refused' if busy == 'analysing' else 'error', str(e)[:500], row['id']))
        except Exception as e:
            log.warning('import %s (%s) failed: %s', row['id'], busy, e)
            with db.tx() as c:
                c.execute("UPDATE imports SET state='error', message=? WHERE id=?", (f'{busy} failed: {e}'[:500], row['id']))
        finally:
            jobs.schedule_csv()
            jobs.trim()


def kick():
    global _thread
    with _lock:
        _wake.set()
        if not _thread or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, name='importer', daemon=True)
            _thread.start()


def resume():
    """After a restart: finish what was interrupted, and forget unfinished uploads older than a day."""
    with db.tx() as c:
        for busy, back in (('analysing', 'queued'), ('approving', 'approve'), ('rejecting', 'reject'), ('attaching', 'attach')):
            c.execute('UPDATE imports SET state=? WHERE state=?', (back, busy))
    cutoff = time.time() - 86400
    for d in config.STAGING_DIR.glob('*'):
        if d.is_dir() and (d / 'upload.json').exists() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
    if _next(db.get()):
        kick()


def busy():
    return bool(_thread and _thread.is_alive() and _next(db.get()))
