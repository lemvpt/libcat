"""The highlight colour (Settings › Options). One colour is chosen; the shades used for text, buttons and focus
rings are derived from it, darker on the light theme and lighter on the dark one, until they are easy to read."""
import colorsys, re
from functools import lru_cache
from . import db

DEFAULT = '#00a8f0'
HEX = re.compile(r'#[0-9a-f]{6}')
LIGHT_BG, DARK_BG = '#f2efe9', '#1d1c20'       # the --soft panels of each theme, the harder case for contrast


def valid(colour):
    """The colour as '#rrggbb', or None. Everything written into the page's CSS passes through here."""
    c = (colour or '').strip().lower()
    return c if HEX.fullmatch(c) else None


def _rgb(h):
    return [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]


def contrast(a, b):
    def lum(h):
        r, g, b_ = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in _rgb(h)]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b_
    x, y = sorted((lum(a), lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def _shade(colour, bg, need, step):
    h, l, s = colorsys.rgb_to_hls(*_rgb(colour))
    while contrast(colour, bg) < need and (l < 1 if step > 0 else l > 0):
        l = min(1, max(0, l + step))
        colour = '#' + ''.join(f'{round(x * 255):02x}' for x in colorsys.hls_to_rgb(h, l, s))
    return colour


@lru_cache(maxsize=16)
def shades(colour):
    if colour == DEFAULT:
        return dict(brand=DEFAULT, light='#0074ab', dark=DEFAULT, icon='#0082c4')
    light = _shade(colour, LIGHT_BG, 4.5, -0.01)
    return dict(brand=colour, light=light, dark=_shade(colour, DARK_BG, 5, 0.01), icon=light)


def current():
    return valid(db.setting('highlight', DEFAULT)) or DEFAULT


def css():
    s = shades(current())
    return f":root{{--brand:{s['brand']};--accent-l:{s['light']};--accent-d:{s['dark']}}}"
