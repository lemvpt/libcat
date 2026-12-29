// PDF reader built on PDF.js (Apache 2.0, Mozilla; vendored in /static/vendor/pdfjs).
import * as pdfjsLib from './vendor/pdfjs/pdf.min.mjs';

globalThis.pdfjsLib = pdfjsLib;             // the viewer components look for it here
const { EventBus, PDFLinkService, PDFFindController, PDFViewer, LinkTarget } = await import('./vendor/pdfjs/pdf_viewer.mjs');

const $ = id => document.getElementById(id);
const base = '/static/vendor/pdfjs/';
pdfjsLib.GlobalWorkerOptions.workerSrc = base + 'pdf.worker.min.mjs';
pdfjsLib.GlobalWorkerOptions.rendererSrc = base + 'pdf.renderer.min.mjs';
const root = document.querySelector('.reader'), stage = $('stage'), box = $('pdf-box');
const slider = $('slider'), loc = $('loc'), place = window.place;
const ZOOM = 'ler-pdf-zoom';
let zoom = 'auto';                          // as wide as the window, up to a comfortable reading size
try { zoom = localStorage.getItem(ZOOM) || zoom; } catch (e) {}

const bus = new EventBus();
const links = new PDFLinkService({ eventBus: bus, externalLinkTarget: LinkTarget.BLANK, externalLinkRel: 'noopener noreferrer' });
const finder = new PDFFindController({ eventBus: bus, linkService: links });
const viewer = new PDFViewer({ container: box, eventBus: bus, linkService: links, findController: finder,
  imageResourcesPath: base + 'images/', annotationMode: pdfjsLib.AnnotationMode.ENABLE, annotationEditorMode: pdfjsLib.AnnotationEditorType.DISABLE });
links.setViewer(viewer);

// ---- position: page and how far down it, so it holds at any zoom or window size
let restoring = !!place.start, moved = false;
const pageDiv = n => viewer.getPageView(n - 1)?.div;
function where() {
  let n = viewer.currentPageNumber;
  const y = box.scrollTop;
  while (n > 1 && pageDiv(n).offsetTop > y + 1) n--;
  while (n < viewer.pagesCount && pageDiv(n).offsetTop + pageDiv(n).offsetHeight <= y) n++;
  const el = pageDiv(n), max = box.scrollHeight - box.clientHeight;
  return { loc: n + ':' + Math.max(0, (y - el.offsetTop) / el.offsetHeight).toFixed(4), frac: max > 8 ? y / max : NaN, page: Math.max(n, viewer.currentPageNumber) };
}
function restore() {
  const [n, f] = place.start.loc.split(':').map(Number), el = pageDiv(n);
  if (el) box.scrollTop = el.offsetTop + (f || 0) * el.offsetHeight;
}
for (const t of ['wheel', 'touchstart', 'pointerdown', 'keydown']) addEventListener(t, () => { moved = true; }, { passive: true, capture: true });
box.addEventListener('scroll', () => { if ((moved || !restoring) && viewer.pagesCount) { const w = where(); place.at(w.loc, w.frac, w.page); } }, { passive: true });

bus.on('pagesinit', () => {
  viewer.currentScaleValue = zoom;
  slider.min = 1; slider.max = viewer.pagesCount; slider.step = 1;
  show(1);
  $('rnav').hidden = false; $('rtools').hidden = false;
  if (place.start) restore();
  const w = where(); place.at(w.loc, w.frac, w.page);
  place.opened(viewer.pagesCount);
});
bus.on('pagesloaded', () => {               // page sizes are only certain now
  if (place.start && !moved) restore();
  setTimeout(() => { restoring = false; }, 150);
});
const show = n => { slider.value = n; loc.textContent = `${n} / ${viewer.pagesCount}`; };
bus.on('pagechanging', e => show(e.pageNumber));
const go = n => { if (n >= 1 && n <= viewer.pagesCount) viewer.currentPageNumber = n; };
$('prev').onclick = () => go(viewer.currentPageNumber - 1);
$('next').onclick = () => go(viewer.currentPageNumber + 1);
slider.addEventListener('input', () => go(Number(slider.value)));

// ---- zoom, remembered in this browser
const keep = v => { zoom = String(v); try { localStorage.setItem(ZOOM, zoom); } catch (e) {} };
$('z-in').onclick = () => { viewer.increaseScale(); keep(viewer.currentScale); };
$('z-out').onclick = () => { viewer.decreaseScale(); keep(viewer.currentScale); };
$('z-fit').onclick = () => { const v = { auto: 'page-width', 'page-width': 'page-fit' }[viewer.currentScaleValue] || 'auto'; viewer.currentScaleValue = v; keep(v); };
bus.on('scalechanging', e => {
  const v = e.presetValue;
  $('z-fit').textContent = v === 'auto' ? 'Auto' : v === 'page-width' ? 'Fit width' : v === 'page-fit' ? 'Fit page' : Math.round(e.scale * 100) + '%';
});
addEventListener('resize', () => { if (/^(auto|page-)/.test(zoom) && viewer.pagesCount) viewer.currentScaleValue = zoom; });

// ---- panels: contents and search
const panels = [['toc-btn', 'toc-panel'], ['find-btn', 'find-panel']];
function panel(id, open) {
  for (const [b, p] of panels) {
    const on = p === id && (open ?? $(p).hidden);
    $(p).hidden = !on; $(b).setAttribute('aria-expanded', String(on));
  }
  if (id === 'find-panel' && !$(id).hidden) $('find-q').select();
}
for (const [b, p] of panels) $(b).onclick = () => panel(p);
$('fs-btn').onclick = () => (document.fullscreenElement ? document.exitFullscreen() : root.requestFullscreen?.())?.catch?.(() => {});
let asked = '';
const find = back => {
  const q = $('find-q').value.trim();
  if (!q) { $('find-n').textContent = ''; return; }
  bus.dispatch('find', { source: window, type: q === asked ? 'again' : '', query: q, caseSensitive: false, entireWord: false, highlightAll: true, findPrevious: back, matchDiacritics: false });
  asked = q;
};
$('find-form').addEventListener('submit', e => { e.preventDefault(); find(false); });
$('find-prev').onclick = () => find(true);
const count = m => { $('find-n').textContent = m?.total ? `${m.current} of ${m.total}` : ''; };
bus.on('updatefindmatchescount', e => count(e.matchesCount));
bus.on('updatefindcontrolstate', e => { if (e.state === 1) $('find-n').textContent = 'Not found'; else count(e.matchesCount); });

document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'f') { e.preventDefault(); panel('find-panel', true); return; }
  if (e.key === 'Escape') panel('');
  if (e.target.matches('input') || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === 'ArrowLeft') go(viewer.currentPageNumber - 1);
  if (e.key === 'ArrowRight') go(viewer.currentPageNumber + 1);
});

function outline(items, ol, depth = 0) {
  for (const it of items) {
    const li = document.createElement('li'), a = document.createElement('a');
    a.href = '#'; a.textContent = (it.title || '').trim() || '—'; a.style.paddingLeft = depth * 14 + 'px';
    a.onclick = e => { e.preventDefault(); if (it.dest) links.goToDestination(it.dest); if (matchMedia('(max-width:900px)').matches) panel(''); };
    li.append(a); ol.append(li);
    if (it.items?.length) outline(it.items, ol, depth + 1);
  }
}

try {
  const big = Number(root.dataset.size) > 20e6;           // large files: fetch only the parts being looked at
  const task = pdfjsLib.getDocument({ url: root.dataset.url, cMapUrl: base + 'cmaps/', cMapPacked: true, standardFontDataUrl: base + 'standard_fonts/',
    wasmUrl: base + 'wasm/', iccUrl: base + 'iccs/', disableAutoFetch: big, disableStream: big, enableXfa: false });
  task.onPassword = (update, why) => { const p = prompt(why === 2 ? 'Wrong password. Try again:' : 'This PDF asks for a password:'); if (p === null) task.destroy(); else update(p); };
  const doc = await task.promise;
  viewer.setDocument(doc); links.setDocument(doc); finder.setDocument(doc);
  const toc = await doc.getOutline().catch(() => null);
  if (toc?.length) outline(toc, $('toc')); else $('toc-btn').hidden = true;
} catch (err) {                              // anything PDF.js can't open: the browser's own viewer
  console.error(err);
  const f = document.createElement('iframe'); f.src = root.dataset.url; f.title = root.dataset.name;
  stage.replaceChildren(f);
  $('rnav').hidden = true; $('rtools').hidden = true;
}
