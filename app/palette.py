"""The highlight colour, chosen by each user on the Account page. One colour is chosen; the shades used for text, buttons and focus
rings are derived from it, darker on the light theme and lighter on the dark one, until they are easy to read. The backgrounds,
lines and grays of both themes take its hue: cold with a cold colour, warm with a warm one, plain gray with a gray."""
import colorsys, math, re
from functools import lru_cache
from jinja2 import pass_context

DEFAULT = '#ff3c00'       # new users, the shared yearly login and the sign-in page
BLUE = '#00a8f0'          # the colour before users could choose; its shades were picked by hand
HEX = re.compile(r'#[0-9a-f]{6}')
# the backgrounds and grays that go with DEFAULT, by CSS name; other colours keep their lightness and change their hue
LIGHT = {'bg': '#faf8f4', 'soft': '#f2efe9', 'hair': '#e4e0d8', 'edge': '#8c8881', 'faint': '#8a8680', 'muted': '#635f5a', 'fg': '#383735', 'sel': '#4b4a4e', 'grip': '#4b4a4e'}
DARK = {'bg': '#151417', 'soft': '#1d1c20', 'hair': '#2c2a2f', 'edge': '#706d76', 'faint': '#8d8a93', 'muted': '#b2afb6', 'fg': '#efedf1', 'sel': '#626167', 'grip': '#a5a4aa'}
TINT = .8                 # how strongly the hue shows; 1 is as much as in the default
FULL = .1                 # a highlight colour with less chroma than this (OKLCH) tints less, down to none for a gray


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


def _oklab(h):
    r, g, b = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in _rgb(h)]
    l, m, s = (math.cbrt(x) for x in (.4122214708 * r + .5363325363 * g + .0514459929 * b, .2119034982 * r + .6806995451 * g + .1073969566 * b,
                                      .0883024619 * r + .2817188376 * g + .6299787005 * b))
    return (.2104542553 * l + .793617785 * m - .0040720468 * s, 1.9779984951 * l - 2.428592205 * m + .4505937099 * s,
            .0259040371 * l + .7827717662 * m - .808675766 * s)


def _hex(L, a, b):
    l, m, s = ((L + x * a + y * b) ** 3 for x, y in ((.3963377774, .2158037573), (-.1055613458, -.0638541728), (-.0894841775, -1.291485548)))
    rgb = (4.0767416621 * l - 3.3077115913 * m + .2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - .3413193965 * s,
           -.0041960863 * l - .7034186147 * m + 1.707614701 * s)
    return '#' + ''.join(f'{round(255 * min(1, max(0, 12.92 * x if x <= .0031308 else 1.055 * x ** (1 / 2.4) - .055))):02x}' for x in rgb)


@lru_cache(maxsize=64)
def tones(colour):
    """(light, dark): the backgrounds and grays that go with a highlight colour."""
    if colour == DEFAULT:
        return LIGHT, DARK
    _, a, b = _oklab(colour)
    chroma = math.hypot(a, b)
    k = TINT / max(chroma, FULL)

    def tint(h):
        L, x, y = _oklab(h)
        c = math.hypot(x, y) * k
        return _hex(L, a * c, b * c)
    return {n: tint(h) for n, h in LIGHT.items()}, {n: tint(h) for n, h in DARK.items()}


@lru_cache(maxsize=64)
def shades(colour):
    """light/dark: for text and controls (4.5:1 or better). title_*: the large site title, which may stay closer to
    the chosen colour (3:1)."""
    LIGHT_BG, DARK_BG = (t['soft'] for t in tones(colour))      # the panels of each theme, the harder case for contrast
    if colour == BLUE:
        return dict(brand=BLUE, light='#0072a8', dark=BLUE, title_light='#0074ab', title_dark=BLUE, icon='#0082c4')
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
            f"--title-l:{s['title_light']};--title-d:{s['title_dark']};"
            + ''.join(f'--{n}-{x}:{h};' for x, t in zip('ld', tones(s['brand'])) for n, h in t.items()) + '}')
