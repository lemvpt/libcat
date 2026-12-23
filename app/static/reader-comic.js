// Comic reader for CBZ and CBR: the server lists the archive and serves one page image at a time.
(function () {
  const root = document.querySelector('.reader');
  const fid = root.dataset.file;
  const stage = document.getElementById('stage');
  const nav = document.getElementById('rnav');
  const slider = document.getElementById('slider');
  const loc = document.getElementById('loc');
  const modeBtn = document.getElementById('mode');
  const key = 'ler-page-' + fid;
  let pages = 0, cur = 0, scroll = false;
  const url = n => `/comic/${fid}/p/${n}`;

  function show(n) {
    cur = Math.max(0, Math.min(pages - 1, n));
    slider.value = cur; loc.textContent = `${cur + 1} / ${pages}`;
    try { localStorage.setItem(key, cur); } catch (e) {}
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

  fetch(`/comic/${fid}/pages`, { credentials: 'same-origin' }).then(r => r.ok ? r.json() : Promise.reject(r.status)).then(d => {
    pages = d.pages;
    if (!pages) throw 'no pages';
    slider.max = pages - 1; nav.hidden = false;
    let saved = 0; try { saved = parseInt(localStorage.getItem(key) || '0', 10) || 0; } catch (e) {}
    show(saved);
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
