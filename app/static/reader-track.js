// Reading position, kept on the server for the signed-in user (not for the shared yearly login).
// The readers call place.at(loc, fraction) whenever the position changes; place.start holds where to open.
window.place = (function () {
  const root = document.querySelector('.reader'), d = root.dataset;
  const on = d.track === '1';
  const start = on && d.loc ? { loc: d.loc, frac: Number(d.frac) || 0 } : null;
  let first = null, last = null, sent = null, timer = 0, settled = 0, begun = !!start;

  const post = body => fetch('/progress/' + d.file, { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json', 'X-CSRF': d.csrf }, body: JSON.stringify(body) })
    .then(r => { if (!r.ok) throw r.status; });
  function send() {
    clearTimeout(timer); timer = 0;
    if (!last || last === sent) return;
    const now = last; sent = now;
    post(now).catch(() => { if (sent === now) sent = null; });
  }
  // Opening a file is not reading it: nothing is saved until the position moves away from where it opened.
  // Nor are the first two pages: with a page number, reading begins on page 3 (or at the end of something shorter).
  function at(loc, frac, page) {
    if (!on || !Number.isFinite(frac)) return;
    frac = Math.min(1, Math.max(0, frac));
    if (!settled) settled = Date.now() + 700;
    if (Date.now() < settled) { first = String(loc); return; }
    if (first !== null && String(loc) === first && !last) return;
    if (!begun && page <= 2 && frac < .995) return;
    begun = true;
    last = { loc: String(loc), frac, page };
    if (!timer) timer = setTimeout(send, 1500);
  }
  addEventListener('pagehide', send);
  document.addEventListener('visibilitychange', () => { if (document.hidden) send(); });
  // Something of one or two pages counts as read once it is open.
  const opened = pages => { if (on && pages >= 1 && pages <= 2) post({ read: true }).catch(() => {}); };
  const api = { on, start, at, opened };
  const pic = document.querySelector('img.page');
  if (pic) { if (pic.complete && pic.naturalWidth) opened(1); else pic.addEventListener('load', () => opened(1), { once: true }); }

  // web pages and text files: a script in the sandboxed page reports by message (files.SCROLL_JS)
  const web = document.querySelector('iframe[data-place]');
  if (web) {
    const go = () => web.contentWindow.postMessage({ ler: 'go', frac: start ? start.frac : 0 }, '*');
    addEventListener('message', e => {
      if (e.source !== web.contentWindow || !e.data) return;
      if (e.data.ler === 'ready') go();
      if (e.data.ler === 'at') { settled = 1; const f = Number(e.data.frac); at(f.toFixed(5), f, e.data.page); }
    });
    go();                                   // in case the page was ready before this script
  }
  const audio = document.querySelector('audio');
  if (audio) {
    const back = () => { if (start) audio.currentTime = Number(start.loc) || 0; };
    if (audio.readyState) back(); else audio.addEventListener('loadedmetadata', back, { once: true });
    audio.addEventListener('timeupdate', () => { if (!audio.paused && audio.duration) { settled = 1; at(audio.currentTime.toFixed(1), audio.currentTime / audio.duration); } });
    audio.addEventListener('pause', send);
    audio.addEventListener('ended', () => { at(audio.duration.toFixed(1), 1); send(); });
  }
  return api;
})();

// Sliders: the part before the handle is filled (app.css), also when a reader moves the handle itself.
document.querySelectorAll('.reader input[type=range]').forEach(el => {
  const { get, set } = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
  const paint = () => {
    const min = Number(el.min) || 0, span = (Number(el.max) || 100) - min, f = span > 0 ? (get.call(el) - min) / span : 0;
    el.style.setProperty('--v', `calc(8px + (100% - 16px) * ${f.toFixed(4)})`);      // the middle of the 16px handle
  };
  Object.defineProperty(el, 'value', { get() { return get.call(el); }, set(v) { set.call(el, v); paint(); } });
  el.addEventListener('input', paint);
  paint();
});
