"""Filesystem: safe paths inside the library, moving to the BIN, renaming, covers, comic pages."""
import html, io, os, re, shutil, subprocess, time, unicodedata, zipfile
from pathlib import Path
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


def html_source(p):
    """The address a saved HTML page names as its own: the browser's "saved from" note, canonical link or og:url."""
    try:
        with open(p, 'rb') as fh:
            t = fh.read(3_000_000).decode('utf-8', 'replace')
    except OSError:
        return ''
    m = re.search(r'<!-- saved from url=\(\d+\)(\S+) -->', t[:4000])
    if m and web_url(m.group(1)):
        return web_url(m.group(1))
    for tag, mark, attr in (('link', r'rel\s*=\s*["\']?canonical\b', 'href'), ('meta', r'property\s*=\s*["\']?og:url\b', 'content')):
        for el in re.finditer(rf'<{tag}\b[^>]*>', t, re.I):
            if re.search(mark, el.group(0), re.I):
                v = re.search(rf'\b{attr}\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))', el.group(0), re.I)
                u = web_url(next((x for x in v.groups() if x), '')) if v else ''
                if u:
                    return u.split('#')[0]
    return ''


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
