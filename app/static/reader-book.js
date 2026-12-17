// EPUB / MOBI / AZW3 / FB2 / CBZ reader built on foliate-js (MIT, vendored in /static/vendor/foliate-js).
import './vendor/foliate-js/view.js';

const root = document.querySelector('.reader');
const stage = document.getElementById('stage');
const nav = document.getElementById('rnav');
const slider = document.getElementById('slider');
const loc = document.getElementById('loc');
const key = 'ler-pos-' + root.dataset.file;

const dark = () => {
  const t = document.documentElement.getAttribute('data-theme');
  return t ? t === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
};
const css = () => `
  @namespace epub "http://www.idpf.org/2007/ops";
  html { color-scheme: ${dark() ? 'dark' : 'light'}; }
  ${dark() ? 'html, body { background: #151417 !important; color: #efedf1 !important; } a { color: #00A8F0 !important; }' : ''}
  p, li, blockquote, dd { line-height: 1.55; hyphens: auto; }
  img, svg { max-width: 100%; height: auto; }
`;

async function open() {
  const view = document.createElement('foliate-view');
  stage.append(view);
  const res = await fetch(root.dataset.url, { credentials: 'same-origin' });
  if (!res.ok) throw new Error('Could not load the file (' + res.status + ')');
  const blob = await res.blob();
  const file = new File([blob], root.dataset.name, { type: blob.type });
  await view.open(file);
  view.renderer.setAttribute('max-inline-size', '720px');
  view.renderer.setAttribute('gap', '6%');
  view.renderer.setStyles?.(css());
  nav.hidden = false;
  view.addEventListener('relocate', e => {
    const { fraction, location } = e.detail;
    slider.value = Math.round((fraction || 0) * 1000);
    loc.textContent = Math.round((fraction || 0) * 100) + '%';
    try { localStorage.setItem(key, e.detail.cfi || ''); } catch (err) {}
  });
  let saved = null;
  try { saved = localStorage.getItem(key); } catch (err) {}
  if (saved) await view.goTo(saved).catch(() => view.renderer.next());
  else await view.renderer.next();
  document.getElementById('prev').onclick = () => view.goLeft();
  document.getElementById('next').onclick = () => view.goRight();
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
  p.style.cssText = 'padding:2rem;max-width:60ch';
  p.textContent = 'This book could not be shown in the browser (' + err.message + '). Use Download instead.';
  stage.append(p);
  console.error(err);
});
