"""The highlight colour, chosen by each user on the Account page. One colour is chosen; the shades used for text, buttons and focus
rings are derived from it, darker on the light theme and lighter on the dark one, until they are easy to read."""
import colorsys, re
from functools import lru_cache
from jinja2 import pass_context

DEFAULT = '#ff3c00'       # new users, the shared yearly login and the sign-in page
BLUE = '#00a8f0'          # the colour before users could choose; its shades were picked by hand
HEX = re.compile(r'#[0-9a-f]{6}')
LIGHT_BG, DARK_BG = '#f2efe9', '#1d1c20'        # the --soft panels of each theme, the harder case for contrast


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


@lru_cache(maxsize=64)
def shades(colour):
    """light/dark: for text and controls (4.5:1 or better). title_*: the large site title, which may stay closer to
    the chosen colour (3:1)."""
    if colour == BLUE:
        return dict(brand=BLUE, light='#0074ab', dark=BLUE, title_light='#0074ab', title_dark=BLUE, icon='#0082c4')
    return dict(brand=colour, light=_shade(colour, LIGHT_BG, 4.5, -0.01), dark=_shade(colour, DARK_BG, 5, 0.01),
                title_light=_shade(colour, LIGHT_BG, 3, -0.01), title_dark=_shade(colour, DARK_BG, 3, 0.01),
                icon=_shade(colour, LIGHT_BG, 3, -0.01))


def of(user):
    """The user's colour, or the default when none was chosen or nobody is signed in."""
    return (valid(user['highlight']) if user else None) or DEFAULT


@pass_context
def highlight(ctx):
    return of(ctx.get('user'))


@pass_context
def css(ctx):
    s = shades(of(ctx.get('user')))
    return (f":root{{--brand:{s['brand']};--accent-l:{s['light']};--accent-d:{s['dark']};"
            f"--title-l:{s['title_light']};--title-d:{s['title_dark']}}}")
