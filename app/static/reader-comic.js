// Comic reader for CBZ and CBR: the server lists the archive and serves one page image at a time.
(function () {
  const root = document.querySelector('.reader');
  const fid = root.dataset.file;
  const stage = document.getElementById('stage');
  const nav = document.getElementById('rnav');
  const slider = document.getElementById('slider');
  const loc = document.getElementById('loc');
  const modeBtn = document.getElementById('mode');
  const place = window.place;                 // where this user is, kept on the server (reader-track.js)
  const key = 'ler-page-' + fid;              // where positions were kept before: used once, then removed
  let pages = 0, cur = 0, scroll = false;
  const url = n => `/comic/${fid}/p/${n}`;

  const mark = () => place.at(cur, pages > 1 ? cur / (pages - 1) : NaN, cur + 1);

  function show(n) {
    cur = Math.max(0, Math.min(pages - 1, n));
    slider.value = cur; loc.textContent = `${cur + 1} / ${pages}`;
    mark();
    if (scroll) { stage.querySelectorAll('img')[cur]?.scrollIntoView(); return; }
    stage.innerHTML = '';
    const img = new Image(); img.className = 'page'; img.alt = `Page ${cur + 1}`; img.src = url(cur);
    stage.append(img);
    const l = document.createElement('button'); l.className = 'tap l'; l.setAttribute('aria-label', 'Previous page'); l.onclick = () => show(cur - 1);
    const r = document.createElement('button'); r.className = 'tap r'; r.setAttribute('aria-label', 'Next page'); r.onclick = () => show(cur + 1);
    stage.append(l, r);
    if (cur + 1 < pages) { const pre = new Image(); pre.src = url(cur + 1); }
  }

  function setScroll(on) {
    scroll = on; modeBtn.setAttribute('aria-pressed', on); modeBtn.textContent = on ? 'Pages' : 'Scroll';
    stage.classList.toggle('scroll', on);
    if (on) {
      stage.innerHTML = '';
      for (let i = 0; i < pages; i++) { const img = new Image(); img.className = 'page'; img.loading = 'lazy'; img.alt = `Page ${i + 1}`; img.src = url(i); stage.append(img); }
      stage.querySelectorAll('img')[cur]?.scrollIntoView();
    } else show(cur);
  }

  // scrolling through the pages moves the position too
  let raf = 0;
  stage.addEventListener('scroll', () => { if (scroll && !raf) raf = requestAnimationFrame(() => {
    raf = 0;
    const mid = stage.scrollTop + stage.clientHeight / 2, imgs = [...stage.querySelectorAll('img')];
    let n = imgs.findIndex(i => i.offsetTop + i.offsetHeight > mid);
    if (stage.scrollTop + stage.clientHeight >= stage.scrollHeight - 4) n = pages - 1;
    if (n >= 0 && n !== cur && imgs[n].complete) { cur = n; slider.value = cur; loc.textContent = `${cur + 1} / ${pages}`; mark(); }
  }); }, { passive: true });

  fetch(`/comic/${fid}/pages`, { credentials: 'same-origin' }).then(r => r.ok ? r.json() : Promise.reject(r.status)).then(d => {
    pages = d.pages;
    if (!pages) throw 'no pages';
    slider.max = pages - 1; nav.hidden = false;
    let saved = parseInt(place.start?.loc || '0', 10) || 0;
    try { if (place.on && !place.start) saved = parseInt(localStorage.getItem(key) || '0', 10) || 0; localStorage.removeItem(key); } catch (e) {}
    show(saved); place.opened(pages);
    document.getElementById('prev').onclick = () => show(cur - 1);
    document.getElementById('next').onclick = () => show(cur + 1);
    slider.addEventListener('input', () => show(parseInt(slider.value, 10)));
    modeBtn.onclick = () => setScroll(!scroll);
    document.addEventListener('keydown', e => {
      if (e.target.matches('input')) return;
      if (e.key === 'ArrowLeft') show(cur - 1);
      if (e.key === 'ArrowRight' || (e.key === ' ' && !scroll)) { e.preventDefault(); show(cur + 1); }
    });
  }).catch(err => {
    stage.innerHTML = '<p class="balloon err" style="margin:2rem">This archive could not be opened. Use Download instead.</p>';
  });
})();
