"""Filesystem: safe paths inside the library, moving to the BIN, renaming, covers, comic pages."""
import html, io, json, os, posixpath, re, secrets, shutil, subprocess, time, unicodedata, zipfile
from pathlib import Path
from urllib.parse import urljoin
from . import config
from .db import jl

IMG_EXT = ('.jpg', '.jpeg', '.png', '.gif', '.webp')
STAGE = '@staging/'      # path prefix of uploaded files that are not in the library yet


def nfc(s):
    return unicodedata.normalize('NFC', s)


def abs_path(rel):
    """Absolute path of a catalogued file, refusing anything outside the library.
    Tries the NFC name first, then NFD (macOS-synced names)."""
    rel = (rel or '').lstrip('/')
    root = config.LIBRARY_ROOT
    if rel.startswith(STAGE):              # uploads waiting for approval live in the data folder
        rel, root = rel[len(STAGE):], config.STAGING_DIR
    for variant in (rel, unicodedata.normalize('NFD', rel)):
        p = (root / variant).resolve()
        if root != p and root not in p.parents:
            raise PermissionError('path outside library')
        if p.exists():
            return p
    return (root / rel).resolve()


def exists(rel):
    try:
        return abs_path(rel).exists()
    except PermissionError:
        return False


def library_file(typed):
    """A path typed by a person -> the catalog path of an existing file in the library, or ValueError saying what is wrong."""
    rel = nfc((typed or '').strip().strip('/').strip())
    if not rel:
        raise ValueError('type the path of a file in the library')
    if '\0' in rel or '..' in rel.split('/') or rel.startswith(STAGE):
        raise ValueError('not a valid library path: ' + rel.replace('\0', ''))
    rel = posixpath.normpath(rel)
    if rel.split('/')[0] in (config.BIN_NAME, config.IMPORT_NAME):
        raise ValueError(f'files in {rel.split("/")[0]} cannot be attached')
    try:
        p = abs_path(rel)
        if p.is_file():
            return rel
        found = p.exists()
    except (OSError, ValueError):          # outside the library, or a name the disk refuses
        found = False
    raise ValueError(('that is a folder, not a file: ' if found else 'no such file in the library: ') + rel)


def ensure_import_dir():
    """The import folder is a permanent drop box: made when missing, never pruned."""
    try:
        (config.LIBRARY_ROOT / config.IMPORT_NAME).mkdir(exist_ok=True)
    except OSError:
        pass


def bin_dir():
    return config.LIBRARY_ROOT / config.BIN_NAME


def move_to_bin(rel, reason):
    """Move a file into LIBRARY/_BIN/<reason>/<original path>. Returns the new absolute path."""
    src = abs_path(rel)
    if not (rel or '').strip() or not src.is_file():      # never a folder: an empty path is the library itself
        raise FileNotFoundError(f'no such file in the library: {rel or "(empty path)"}')
    dst = bin_dir() / reason / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst = dst.with_name(f'{dst.stem} [{time.strftime("%Y%m%d-%H%M%S")}]{dst.suffix}')
    shutil.move(str(src), str(dst))
    prune_empty(src.parent)
    return dst


def prune_empty(d):
    """Remove empty folders upwards (ignoring .DS_Store), never the library root, the BIN or the import folder."""
    d = Path(d)
    root = config.LIBRARY_ROOT
    keep = (root / config.BIN_NAME, root / config.IMPORT_NAME)
    while d != root and root in d.parents and d not in keep:
        try:
            entries = [e for e in os.listdir(d) if e != '.DS_Store']
            if entries:
                return
            ds = d / '.DS_Store'
            if ds.exists():
                ds.unlink()
            d.rmdir()
        except OSError:
            return
        d = d.parent


def rename(rel, new_rel):
    src, dst = abs_path(rel), (config.LIBRARY_ROOT / new_rel).resolve()
    if config.LIBRARY_ROOT not in dst.parents:
        raise PermissionError('target outside library')
    if dst.exists():
        raise FileExistsError(new_rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.rename(src, dst)
    prune_empty(src.parent)


# ---------- naming convention: Author - Year - Title - Subtitle.ext ----------
MAX_NAME = 140
ORG = re.compile(r'\b(association|institute|university|universidade|society|organi[sz]ation|inc|ltd|press|museum|'
                 r'committee|group|council|foundation|computer|corporation|company|agency|commission|centre|center|'
                 r'ministry|department|office|collective|lab|laboratory|iso|w3c|omg|ieee|acm|unesco)\b', re.I)


def clean(s):
    s = nfc(str(s or ''))
    s = re.sub(r'\?\s+(?=\S)', ' - ', s).replace(':', ' -')
    s = re.sub(r'[/\\|]', '-', s)
    s = re.sub(r'[?*"<>\x00-\x1f]', '', s)
    return re.sub(r'\s+', ' ', s).strip()


def family(a):
    a = a.strip()
    if ',' in a:
        return a.split(',')[0].strip()
    if ORG.search(a) or len(a.split()) > 3:
        return a
    return a.split()[-1] if ' ' in a else a


def authors_part(w):
    au = [family(a) for a in jl(w['authors']) if a.strip()]
    if not au:
        return ''
    s = au[0] if len(au) == 1 else f'{au[0]} & {au[1]}' if len(au) == 2 else f'{au[0]} et al.'
    if w['editors_only']:
        s += ' (Eds.)' if len(au) > 1 else ' (Ed.)'
    return clean(s)


def base_name(w, series_name=None):
    title, sub = clean(w['title'] or 'Untitled'), clean(w['subtitle'] or '')
    if w['type'] == 'comic' and series_name and w['series_index']:
        try:
            n = f"{int(float(w['series_index'])):03d}"
        except ValueError:
            n = clean(w['series_index'])
        return f"{clean(series_name)} #{n}" + (f" ({w['year']})" if w['year'] else '')
    head = authors_part(w)
    year = str(w['year']) if w['year'] else 'n.d.'
    tail = f" - Vol. {clean(w['volume'])}" if w['volume'] and w['type'] not in ('article-journal',) else ''
    if sub and re.sub(r'\W+', ' ', sub).lower().strip() in re.sub(r'\W+', ' ', title).lower():
        sub = ''
    core = title + (f' - {sub}' if sub else '')
    pre = f'{head} - {year} - ' if head else ''
    post = '' if head else f' - {year}'
    room = MAX_NAME - len(pre) - len(post) - len(tail)
    if len(core) > room:
        core = core[:max(room, 30)].rsplit(' ', 1)[0].rstrip(' -,;')
    return (pre + core + post + tail).rstrip('. ')


def area_folders():
    """(old numbered name, name) of every subject folder. The numbers stay as internal codes only."""
    return [(f'{c} {n}', n) for c, n in config.AREAS.items()] + [('99 ' + config.UNSORTED, config.UNSORTED)]


def private(path):
    """In the subject folder of personal documents."""
    name = config.AREAS['90'].casefold()
    return not {f'90 {name}', name}.isdisjoint((path or '').casefold().split('/'))


def area_folder(code):
    """The subject folder's name. A library that still has the numbered folder keeps using it until
    Settings › Maintenance › Remove folder numbers has run, so one subject never gets two folders."""
    name = config.AREAS.get(code, config.UNSORTED)
    old = f"{code if code in config.AREAS else '99'} {name}"
    return old if (config.LIBRARY_ROOT / old).is_dir() and not (config.LIBRARY_ROOT / name).exists() else name


# ---------- where a saved web page came from ----------
def web_url(s):
    """A clean http(s) address, or '' (anything else must never become a link)."""
    s = html.unescape(str(s or '')).strip()
    return s if re.fullmatch(r'https?://[^\s<>"\'/?#]+\.[^\s<>"]+', s, re.I) and len(s) < 1000 else ''


def _attr(tag, name):
    m = re.search(rf'(?<![\w-]){name}\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))', tag, re.I)
    return html.unescape(next((x for x in m.groups() if x is not None), '')).strip() if m else ''


def html_source(p):
    """The address a saved HTML page gives as its own, from the most to the least direct sign; '' when it gives none.
    Only full http(s) addresses count: nothing is guessed from the title or the site's name."""
    try:
        with open(p, 'rb') as fh:
            t = fh.read(8_000_000).decode('utf-8', 'replace')
    except OSError:
        return ''
    top = t[:6000]
    # notes left by the program that saved the page: browsers, SingleFile, HTTrack
    for pat in (r'<!-- saved from url=\(\d+\)(\S+) -->', r'<!--\s*Page saved with SingleFile\s+url:\s*(\S+)',
                r'<!-- Mirrored from (\S+) by HTTrack'):
        m = re.search(pat, top)
        if m:
            u = m.group(1) if '://' in m.group(1) else 'http://' + m.group(1)
            if web_url(u):
                return web_url(u)
    m = re.search(r'__wm\.wombat\("(https?://[^"]+)","(\d{14})"', t)          # a page saved from the Internet Archive
    if m and web_url(m.group(1)):
        return f'https://web.archive.org/web/{m.group(2)}/{web_url(m.group(1))}'
    links = [(_attr(x, 'rel').lower().split(), _attr(x, 'href')) for x in re.findall(r'<link\b[^>]*>', t, re.I)]
    metas = [((_attr(x, 'property') or _attr(x, 'name') or _attr(x, 'itemprop')).lower(), _attr(x, 'content'))
             for x in re.findall(r'<meta\b[^>]*>', t, re.I)]
    b = re.search(r'<base\b[^>]*>', t, re.I)
    base = web_url(_attr(b.group(0), 'href')) if b else ''
    named = [h for rel, h in links if 'canonical' in rel]
    for key in ('og:url', 'twitter:url', 'citation_public_url', 'citation_abstract_html_url', 'dc.identifier', 'dcterms.identifier'):
        named += [v for n, v in metas if n == key]
    for v in named:
        u = web_url(v) or (web_url(urljoin(base, v)) if base and v else '')
        if u:
            return u.split('#')[0]
    for block in re.findall(r'<script\b[^>]*application/ld\+json[^>]*>(.*?)</script>', t, re.I | re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        nodes = data if isinstance(data, list) else data.get('@graph', [data]) if isinstance(data, dict) else []
        for n in nodes if isinstance(nodes, list) else [nodes]:
            if not isinstance(n, dict) or not re.search(r'Article|WebPage|BlogPosting|Report|Chapter', str(n.get('@type', ''))):
                continue
            me = n.get('mainEntityOfPage')
            u = web_url(str((me.get('@id') if isinstance(me, dict) else me) or n.get('url') or ''))
            if u:
                return u.split('#')[0]
    # "Save as" turns links inside the page into full addresses: several of them agreeing on one address give it away
    ids = {x.lower() for x in re.findall(r'\b(?:id|name)\s*=\s*["\']([^"\']+)', t, re.I)}
    seen = {}
    for u, frag in re.findall(r'<a\b[^>]*?\shref\s*=\s*["\'](https?://[^"\'#]+)#([^"\']+)["\']', t, re.I):
        if html.unescape(frag).lower() in ids:
            seen.setdefault(html.unescape(u), set()).add(frag)
    best = sorted(seen, key=lambda u: -len(seen[u]))
    if best and len(seen[best[0]]) >= 3 and (len(best) == 1 or len(seen[best[0]]) > 2 * len(seen[best[1]])):
        return web_url(best[0])
    return ''


def fill_source(c, wid):
    """Give a record without a source link the address named by one of its HTML files (main file first)."""
    w = c.execute('SELECT url FROM works WHERE id=?', (wid,)).fetchone()
    if not w or w['url']:
        return ''
    for r in c.execute("""SELECT f.path FROM work_files wf JOIN files f ON f.id=wf.file_id WHERE wf.work_id=? AND f.filetype='html'
                          AND f.missing=0 ORDER BY wf.role='primary' DESC, f.id""", (wid,)).fetchall():
        try:
            u = html_source(abs_path(r['path']))
        except PermissionError:
            continue
        if u:
            c.execute('UPDATE works SET url=? WHERE id=?', (u, wid))
            return u
    return ''


# Runs inside a page shown in the reader. The page is sandboxed on its own origin, so it talks to the reader by message.
SCROLL_JS = '''(()=>{let user=false,t=0,mine=0;const e=document.scrollingElement||document.documentElement,
max=()=>e.scrollHeight-innerHeight,say=()=>{t=0;const m=max();if(m>8)parent.postMessage({ler:"at",frac:Math.min(1,Math.max(0,scrollY/m)),page:1+Math.floor(scrollY/innerHeight)},"*")};
let want=0;const go=()=>{if(!user&&want){mine=Date.now();scrollTo({top:want*max(),behavior:"instant"})}};
addEventListener("message",v=>{if(v.source===parent&&v.data&&v.data.ler==="go"){want=+v.data.frac||0;go()}});
for(const n of["wheel","touchstart","pointerdown","keydown"])addEventListener(n,()=>{user=true},{passive:true,capture:true});
addEventListener("scroll",()=>{if(Date.now()-mine>400)user=true;if(user&&!t)t=setTimeout(say,300)},{passive:true});
addEventListener("load",go);addEventListener("DOMContentLoaded",()=>new ResizeObserver(go).observe(document.body));
parent.postMessage({ler:"ready"},"*")})()'''


def text_view(p, nonce):
    """A plain text file as a page, so the reader can follow the position in it."""
    raw = Path(p).read_bytes()
    enc = 'utf-16' if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
    try:
        t = raw.decode(enc)
    except UnicodeDecodeError:
        t = raw.decode('cp1252', 'replace')
    return (f'<!doctype html><meta charset="utf-8"><script nonce="{nonce}">{SCROLL_JS}</script>'
            '<style>body{margin:0 auto;max-width:80ch;padding:24px 16px}pre{font:15px/1.6 ui-monospace,Menlo,monospace;white-space:pre-wrap;overflow-wrap:anywhere;margin:0}</style>'
            f'<pre>{html.escape(t)}</pre>').encode()


def html_view(p, source, own_url, nonce):
    """A saved web page prepared for the viewer: relative styles, images and links point to the page's original
    address, links open in a new tab, links inside the page still jump. The file on disk is not touched.
    The page's scripts stay off: the response's Content-Security-Policy sandboxes it and lets only SCROLL_JS run
    (see main.serve_html)."""
    raw = Path(p).read_bytes()
    m = re.search(rb'<meta[^>]+charset\s*=\s*["\']?([\w-]+)', raw[:4096], re.I)
    enc = 'utf-16' if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig' if raw[:3] == b'\xef\xbb\xbf' else m.group(1).decode() if m else 'utf-8'
    try:
        t = raw.decode(enc)
    except (LookupError, UnicodeDecodeError):
        try:
            t = raw.decode('utf-8')
        except UnicodeDecodeError:
            t = raw.decode('cp1252', 'replace')
    base = web_url(source) or 'https://source.invalid/'      # unknown address: relative parts just fail to load
    old = re.search(r'<base\b[^>]*>', t, re.I)
    if old and _attr(old.group(0), 'href'):
        base = web_url(urljoin(base, _attr(old.group(0), 'href'))) or base
    t = re.sub(r'<base\b[^>]*>', '', t, flags=re.I)
    t = re.sub(r'</?noscript\b[^>]*>', '', t, flags=re.I)       # what the page shows without its scripts

    def meta(m):      # the page's own policies must not block its styles or send our address along
        return '' if _attr(m.group(0), 'http-equiv').lower() in ('content-security-policy', 'refresh') \
            or _attr(m.group(0), 'name').lower() == 'referrer' else m.group(0)

    def link(m):      # both need a cross-origin permission that a sandboxed page does not get
        return re.sub(r'\s(?:crossorigin|integrity)(?:\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+))?(?=[\s/>])', '', m.group(0), flags=re.I)

    def img(m):       # images a script would have filled in while scrolling
        tag = m.group(0)
        for a in ('srcset', 'src'):
            lazy, now = _attr(tag, f'data-{a}'), _attr(tag, a)
            if lazy and (not now or now.startswith('data:')):
                tag = re.sub(rf'(?<![\w-]){a}\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+)', '', tag, flags=re.I)
                tag = tag[:4] + f' {a}="{html.escape(lazy)}"' + tag[4:]
        return tag

    t = re.sub(r'<meta\b[^>]*>', meta, t, flags=re.I)
    t = re.sub(r'<link\b[^>]*>', link, t, flags=re.I)
    t = re.sub(r'<img\b[^>]*>', img, t, flags=re.I)
    own = html.escape(own_url)
    t = re.sub(r'(<a\b[^>]*?\shref\s*=\s*)(["\']?)#([^"\'\s>]*)\2', lambda m: f'{m[1]}"{own}#{m[3]}" target="_self"', t, flags=re.I)
    # some pages stay invisible until their script has run; scripts are off here, so show them
    add = (f'<base href="{html.escape(base)}" target="_blank">'
           '<style>html,body{opacity:1!important;visibility:visible!important}</style>'
           f'<script nonce="{nonce}">{SCROLL_JS}</script>')
    head = re.search(r'<head\b[^>]*>', t, re.I) or re.search(r'<html\b[^>]*>', t, re.I) or re.match(r'\s*<!doctype[^>]*>', t, re.I)
    at = head.end() if head else 0
    return (t[:at] + add + t[at:]).encode('utf-8', 'replace')


# ---------- permissions check for diagnostics ----------
def check_rw(path):
    """Create, write, rename and delete a probe file in `path`. Returns (ok, message)."""
    path = Path(path)
    if not path.exists():
        return False, 'folder does not exist'
    probe = path / f'.ler-probe-{os.getpid()}-{int(time.time())}'
    try:
        probe.write_text('probe')
        moved = probe.with_suffix('.moved')
        probe.rename(moved)
        if moved.read_text() != 'probe':
            return False, 'read back failed'
        moved.unlink()
        return True, 'read, write, rename and delete OK'
    except OSError as e:
        for p in (probe, probe.with_suffix('.moved')):
            try:
                p.unlink()
            except OSError:
                pass
        return False, f'{type(e).__name__}: {e.strerror or e}'


# ---------- covers ----------
def _thumb(data_or_img, out):
    from PIL import Image
    img = data_or_img if hasattr(data_or_img, 'size') else Image.open(io.BytesIO(data_or_img))
    if img.format == 'JPEG':
        img.draft('RGB', (720, 1040))    # decode a reduced JPEG: far less memory for large scans
    img = img.convert('RGB')
    img.thumbnail((360, 520))
    img.save(out, 'WEBP', quality=72)
    return out


def own_cover(name):
    """Path of an uploaded cover image (works.cover holds its name)."""
    return config.OWN_COVERS_DIR / f'{name}.webp'


def cover_size(own, file_id):
    """(width, height) of a record's cover image, uploaded or made from its file; None when there is none yet."""
    from PIL import Image
    p = own_cover(own) if own else config.COVERS_DIR / f'{file_id}.webp'
    try:
        with Image.open(p) as img:      # reads the header only
            return img.size
    except (OSError, ValueError):
        return None


def save_own_cover(data):
    """Store an uploaded image as a cover; returns its name. ValueError when it is not a usable image."""
    from PIL import Image, ImageOps
    try:
        img = Image.open(io.BytesIO(data), formats=('JPEG', 'PNG', 'WEBP', 'GIF'))
        if img.width * img.height > 60_000_000:
            raise ValueError('The image is too large: use one under 60 megapixels')
        if min(img.size) < 40:
            raise ValueError('The image is too small')
        if img.format == 'JPEG':
            img.draft('RGB', (1000, 1500))
        img = ImageOps.exif_transpose(img)       # phone photos are often stored sideways
        img.thumbnail((600, 900))
        if img.mode != 'RGB':                    # transparent parts become white
            img = img.convert('RGBA')
            img = Image.alpha_composite(Image.new('RGBA', img.size, 'white'), img).convert('RGB')
        buf = io.BytesIO(); img.save(buf, 'WEBP', quality=80)
    except ValueError as e:
        raise ValueError(str(e) if str(e).startswith('The image') else 'The image could not be read') from None
    except Exception:
        raise ValueError('Use a JPEG, PNG, WebP or GIF image') from None
    name = secrets.token_hex(8)
    own_cover(name).write_bytes(buf.getvalue())
    return name


def drop_own_cover(name):
    if name:
        own_cover(name).unlink(missing_ok=True)


def archive_list(p):
    """Image members of a comic archive, in reading order."""
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            names = [n for n in z.namelist() if n.lower().endswith(IMG_EXT) and '__MACOSX' not in n]
    else:
        r = subprocess.run(['bsdtar', '-tf', str(p)], capture_output=True, timeout=60)
        names = [n for n in r.stdout.decode('utf-8', 'replace').splitlines() if n.lower().endswith(IMG_EXT)]
    key = lambda s: [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', s)]
    return sorted(names, key=key)


def archive_member(p, name):
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            return z.read(name)
    r = subprocess.run(['bsdtar', '-xOf', str(p), name], capture_output=True, timeout=60)
    if r.returncode:
        raise OSError(r.stderr.decode('utf-8', 'replace')[:200])
    return r.stdout


def epub_cover(p):
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        cont = z.read('META-INF/container.xml').decode('utf-8', 'replace')
        opf_path = re.search(r'full-path="([^"]+)"', cont).group(1)
        opf = z.read(opf_path).decode('utf-8', 'replace')
        base = os.path.dirname(opf_path)
        href = None
        m = re.search(r'<meta[^>]+name="cover"[^>]+content="([^"]+)"', opf) or \
            re.search(r'<meta[^>]+content="([^"]+)"[^>]+name="cover"', opf)
        if m:
            im = re.search(r'<item[^>]+id="%s"[^>]*>' % re.escape(m.group(1)), opf)
            if im:
                href = re.search(r'href="([^"]+)"', im.group(0)).group(1)
        if not href:
            im = re.search(r'<item[^>]+properties="[^"]*cover-image[^"]*"[^>]*>', opf)
            if im:
                href = re.search(r'href="([^"]+)"', im.group(0)).group(1)
        if not href:
            cands = [n for n in names if 'cover' in n.lower() and n.lower().endswith(IMG_EXT)]
            if cands:
                return z.read(cands[0])
            return None
        from urllib.parse import unquote
        full = os.path.normpath(os.path.join(base, unquote(href))).replace('\\', '/')
        return z.read(full)


def make_cover(file_row):
    """Create data/covers/<file id>.webp. Returns the path or None."""
    out = config.COVERS_DIR / f"{file_row['id']}.webp"
    if out.exists():
        return out
    p = abs_path(file_row['path'])
    ft = (file_row['filetype'] or '').lower()
    try:
        if ft == 'pdf':
            import tempfile
            with tempfile.TemporaryDirectory() as td:   # writing to stdout ('-') is unreliable in some poppler builds
                prefix = os.path.join(td, 'c')
                r = subprocess.run(['pdftoppm', '-f', '1', '-l', '1', '-scale-to', '520', '-jpeg', '-singlefile', str(p), prefix],
                                   capture_output=True, timeout=90)
                jpg = prefix + '.jpg'
                if r.returncode or not os.path.exists(jpg):
                    return None
                with open(jpg, 'rb') as fh:
                    return _thumb(fh.read(), out)
        if ft == 'epub':
            data = epub_cover(p)
            return _thumb(data, out) if data else None
        if ft in ('cbz', 'cbr'):
            names = archive_list(p)
            return _thumb(archive_member(p, names[0]), out) if names else None
        if ft in ('jpg', 'png', 'gif', 'webp'):
            from PIL import Image
            return _thumb(Image.open(p), out)
    except Exception:
        return None
    return None
