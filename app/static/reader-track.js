// Reading position, kept on the server for the signed-in user (not for the shared yearly login).
// The readers call place.at(loc, fraction) whenever the position changes; place.start holds where to open.
window.place = (function () {
  const root = document.querySelector('.reader'), d = root.dataset;
  const on = d.track === '1';
  const start = on && d.loc ? { loc: d.loc, frac: Number(d.frac) || 0 } : null;
  let first = null, last = null, sent = null, timer = 0, settled = 0;

  function send() {
    clearTimeout(timer); timer = 0;
    if (!last || last === sent) return;
    const now = last; sent = now;
    fetch('/progress/' + d.file, { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json', 'X-CSRF': d.csrf }, body: JSON.stringify(now) })
      .then(r => { if (!r.ok) throw r.status; }).catch(() => { if (sent === now) sent = null; });
  }
  // Opening a file is not reading it: nothing is saved until the position moves away from where it opened.
  function at(loc, frac) {
    if (!on || !Number.isFinite(frac)) return;
    frac = Math.min(1, Math.max(0, frac));
    if (!settled) settled = Date.now() + 700;
    if (Date.now() < settled) { first = String(loc); return; }
    if (first !== null && String(loc) === first && !last) return;
    last = { loc: String(loc), frac };
    if (!timer) timer = setTimeout(send, 1500);
  }
  addEventListener('pagehide', send);
  document.addEventListener('visibilitychange', () => { if (document.hidden) send(); });
  const api = { on, start, at };

  // web pages and text files: a script in the sandboxed page reports by message (files.SCROLL_JS)
  const web = document.querySelector('iframe[data-place]');
  if (web) {
    const go = () => web.contentWindow.postMessage({ ler: 'go', frac: start ? start.frac : 0 }, '*');
    addEventListener('message', e => {
      if (e.source !== web.contentWindow || !e.data) return;
      if (e.data.ler === 'ready') go();
      if (e.data.ler === 'at') { settled = 1; const f = Number(e.data.frac); at(f.toFixed(5), f); }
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
