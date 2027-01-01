// EPUB / MOBI / AZW3 / FB2 reader built on foliate-js (MIT, vendored in /static/vendor/foliate-js).
// Reading options (size, font, spacing, columns, width, layout, alignment, tone, brightness) are kept in this browser.
import './vendor/foliate-js/view.js';

const $ = id => document.getElementById(id);
const root = document.querySelector('.reader');
const stage = $('stage');
const nav = $('rnav');
const slider = $('slider');
const loc = $('loc');
const place = window.place;                 // where this user is, kept on the server (reader-track.js)
const key = 'ler-pos-' + root.dataset.file;   // where positions were kept before: used once, then removed
const OPT_KEY = 'ler-reader-opts';
const DEFAULTS = { size: 100, font: 'book', lh: '1.55', cols: '2', width: '720', flow: 'paginated', justify: '0', tone: 'auto', bright: 100 };
let opts = { ...DEFAULTS };
try { Object.assign(opts, JSON.parse(localStorage.getItem(OPT_KEY) || '{}')); } catch (e) {}
const save = () => { try { localStorage.setItem(OPT_KEY, JSON.stringify(opts)); } catch (e) {} };

const siteDark = () => {
  const t = document.documentElement.getAttribute('data-theme');
  return t ? t === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
};
const cssVar = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();   // the site's highlight colour and its grays
const TONES = {
  light: [cssVar('--bg-l'), cssVar('--fg-l'), cssVar('--accent-l')], sepia: ['#f4ecd8', '#4f3d2c', '#8a4b14'], gray: ['#d8d6d2', '#202022', `color-mix(in srgb, ${cssVar('--accent-l')} 75%, #000)`],
  dark: [cssVar('--bg-d'), '#e6e4e8', cssVar('--accent-d')], black: ['#000000', '#c9c7cc', cssVar('--accent-d')],
};
const tone = () => TONES[opts.tone] || (siteDark() ? TONES.dark : null);
const FONTS = { serif: 'Georgia, "Iowan Old Style", "Palatino Linotype", Palatino, serif', sans: 'Barlow, "Helvetica Neue", Helvetica, Arial, sans-serif' };

const css = () => {
  const t = tone();
  const f = FONTS[opts.font];
  return `
  @namespace epub "http://www.idpf.org/2007/ops";
  html { color-scheme: ${(opts.tone === 'auto' ? siteDark() : ['dark', 'black'].includes(opts.tone)) ? 'dark' : 'light'}; font-size: ${opts.size}% !important; }
  ${t ? `html, body { background: ${t[0]} !important; color: ${t[1]} !important; } a, a:visited { color: ${t[2]} !important; }
         body * { color: inherit !important; background-color: transparent !important; border-color: currentColor; }` : ''}
  p, li, blockquote, dd, div { line-height: ${opts.lh} !important; }
  ${f ? `body, p, li, blockquote, dd, div, span, h1, h2, h3, h4, h5, h6 { font-family: ${f} !important; }` : ''}
  p, li, blockquote, dd { hyphens: auto; ${opts.justify === '1' ? 'text-align: justify !important;' : ''} }
  img, svg { max-width: 100%; height: auto; }
`;
};

let view, opened = false;
const dim = () => { if (view) view.style.filter = opts.bright < 100 ? `brightness(${opts.bright / 100})` : ''; $('bright-val').textContent = opts.bright + '%'; };
function apply() {
  if (!view) return;
  const r = view.renderer;
  r.setAttribute('flow', opts.flow);
  r.setAttribute('max-column-count', opts.cols);
  r.setAttribute('max-inline-size', opts.width + 'px');
  r.setAttribute('gap', '6%');
  r.setStyles?.(css());
  const t = tone();
  stage.style.background = t ? t[0] : '';
  dim();
  // controls reflect the options
  $('size-val').textContent = opts.size + '%';
  document.querySelectorAll('[data-opt][data-val]').forEach(b => b.setAttribute('aria-pressed', String(opts[b.dataset.opt]) === b.dataset.val));
  $('bright').value = opts.bright;
}

// ---- panels
function panel(btn, el, show) {
  const open = show ?? el.hidden;
  document.querySelectorAll('.reader-panel').forEach(p => { p.hidden = true; });
  document.querySelectorAll('#toc-btn,#opt-btn').forEach(b => b.setAttribute('aria-expanded', 'false'));
  el.hidden = !open;
  btn.setAttribute('aria-expanded', String(open));
}
$('toc-btn').onclick = () => panel($('toc-btn'), $('toc-panel'));
$('opt-btn').onclick = () => panel($('opt-btn'), $('opt-panel'));
document.addEventListener('keydown', e => { if (e.key === 'Escape') document.querySelectorAll('.reader-panel').forEach(p => p.hidden = true); });
$('fs-btn').onclick = () => (document.fullscreenElement ? document.exitFullscreen() : root.requestFullscreen?.())?.catch?.(() => {});

$('opt-panel').addEventListener('click', e => {
  const b = e.target.closest('[data-opt]');
  if (!b) return;
  if (b.dataset.opt === 'size') {
    const step = Number(b.dataset.step);
    opts.size = step ? Math.min(220, Math.max(70, opts.size + step)) : 100;
  } else opts[b.dataset.opt] = b.dataset.val;
  save(); apply();
});
// only the light changes while dragging: laying the chapter out again at every step (apply) made the handle lose the drag
$('bright').addEventListener('input', e => { opts.bright = Number(e.target.value); dim(); });
$('bright').addEventListener('change', save);
$('opt-reset').onclick = () => { opts = { ...DEFAULTS }; save(); apply(); };
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => opts.tone === 'auto' && apply());

// ---- contents
function buildToc(items, ol, depth = 0) {
  for (const it of items || []) {
    const li = document.createElement('li');
    const a = document.createElement('a');
    a.href = '#'; a.textContent = (it.label || '').trim() || '—'; a.dataset.href = it.href || '';
    a.style.paddingLeft = (depth * 14) + 'px';
    a.onclick = ev => { ev.preventDefault(); if (it.href) view.goTo(it.href).catch(() => {}); if (matchMedia('(max-width: 900px)').matches) $('toc-panel').hidden = true; };
    li.append(a);
    ol.append(li);
    if (it.subitems?.length) buildToc(it.subitems, ol, depth + 1);
  }
}

const pageOf = d => d.location ? d.location.current + 1 : undefined;      // e-books have no pages: a stretch of about 1,500 characters
async function open() {
  view = document.createElement('foliate-view');
  stage.prepend(view);
  const res = await fetch(root.dataset.url, { credentials: 'same-origin' });
  if (!res.ok) throw new Error('Could not load the file (' + res.status + ')');
  const blob = await res.blob();
  const file = new File([blob], root.dataset.name, { type: blob.type });
  await view.open(file);
  apply();
  nav.hidden = false;
  $('rtools').hidden = false;
  const toc = view.book.toc || [];
  if (toc.length) buildToc(toc, $('toc'));
  else $('toc').innerHTML = '<li class="faint" style="padding:8px 0">This book has no table of contents.</li>';
  view.addEventListener('relocate', e => {
    const { fraction, tocItem } = e.detail;
    slider.value = Math.round((fraction || 0) * 1000);
    loc.textContent = Math.round((fraction || 0) * 100) + '%';
    if (opened) place.at(e.detail.cfi || '', fraction || 0, pageOf(e.detail));
    document.querySelectorAll('#toc a').forEach(a => a.toggleAttribute('aria-current', !!tocItem && a.dataset.href === tocItem.href));
  });
  let saved = place.start?.loc || null;
  try { if (place.on && !saved) saved = localStorage.getItem(key); localStorage.removeItem(key); } catch (err) {}
  if (saved) await view.goTo(saved).catch(() => view.renderer.next());
  else await view.renderer.next();
  opened = true;
  if (view.lastLocation) place.at(view.lastLocation.cfi || '', view.lastLocation.fraction || 0, pageOf(view.lastLocation));
  $('prev').onclick = () => view.goLeft();
  $('next').onclick = () => view.goRight();
  slider.addEventListener('change', () => view.goToFraction(slider.value / 1000));
  document.addEventListener('keydown', e => {
    if (e.target.matches('input')) return;
    if (e.key === 'ArrowLeft') view.goLeft();
    if (e.key === 'ArrowRight' || e.key === ' ') view.goRight();
  });
}

open().catch(err => {
  stage.innerHTML = '';
  const p = document.createElement('p');
  p.className = 'balloon err'; p.style.margin = '2rem';
  p.textContent = 'This book could not be shown in the browser (' + err.message + '). Use Download instead.';
  stage.append(p);
  console.error(err);
});
