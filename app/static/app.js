// Biblioteca: small progressive enhancements. Everything works without JS except copy buttons and live job status.
(function () {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];

  // theme toggle (light / dark / system), remembered locally
  const themeLabel = () => {
    const t = document.documentElement.getAttribute('data-theme');
    const dark = t ? t === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
    $$('.theme-label').forEach(el => el.textContent = dark ? 'Light mode' : 'Dark mode');
    $$('.theme-toggle').forEach(b => { const l = dark ? 'Light mode' : 'Dark mode'; b.setAttribute('aria-label', l); b.title = l; b.classList.toggle('is-dark', dark); });
    return dark;
  };
  themeLabel();
  $$('.theme-toggle').forEach(b => b.addEventListener('click', () => {
    const next = themeLabel() ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('ler-theme', next); } catch (e) {}
    themeLabel();
  }));

  // mobile menu
  const burger = $('#burger'), side = $('#side');
  if (burger && side) burger.addEventListener('click', () => {
    const open = side.classList.toggle('open');
    burger.setAttribute('aria-expanded', open);
    document.body.style.overflow = open ? 'hidden' : '';
  });

  // keep nav <details> open state
  $$('details.nav-d[id]').forEach(d => {
    try { if (localStorage.getItem('ler-d-' + d.id) === '1') d.open = true; } catch (e) {}
    d.addEventListener('toggle', () => { try { localStorage.setItem('ler-d-' + d.id, d.open ? '1' : '0'); } catch (e) {} });
  });

  // checklists in the navigation submit on change
  $$('form.auto').forEach(f => f.addEventListener('change', e => { if (e.target.matches('input[type=checkbox],select')) f.requestSubmit(); }));
  $$('form.auto .nav-apply').forEach(b => b.hidden = true);

  // advanced search: show how many boxes are ticked in each collapsed group
  $$('details.adv-d').forEach(d => {
    const out = $('[data-count]', d);
    const upd = () => { const n = $$('input[type=checkbox]:checked', d).length; out.textContent = n ? n + ' selected' : ''; };
    d.addEventListener('change', upd);
    d.closest('form')?.addEventListener('reset', () => setTimeout(upd));
    upd();
  });

  // filter long checklists by typing
  $$('[data-filter]').forEach(inp => {
    const list = $(inp.dataset.filter);
    inp.addEventListener('input', () => {
      const q = inp.value.trim().toLowerCase();
      const fold = s => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();   // accents don't matter
      const fq = fold(q);
      let shown = 0;
      $$('label, [data-item]', list).forEach(l => {
        l.hidden = fq && !fold(l.textContent + ' ' + [...l.querySelectorAll('input[type=text]')].map(i => i.value).join(' ')).includes(fq) && !l.querySelector('input:checked');
        if (!l.hidden) shown++;
      });
      $$('[data-group]', list).forEach(g => g.hidden = !$('[data-item]:not([hidden])', g));
      const none = $('.idx-none', list); if (none) none.hidden = shown > 0;
      const cnt = inp.dataset.filterCount && $(inp.dataset.filterCount);
      if (cnt) { const noun = cnt.dataset.noun; cnt.textContent = shown.toLocaleString('en') + ' ' + (shown === 1 ? noun : noun + 's'); }
    });
  });

  // covers: an empty (204) or broken image shows the typographic placeholder
  document.addEventListener('error', e => {
    if (e.target.tagName === 'IMG' && e.target.closest('.cover')) e.target.closest('.cover').classList.add('none');
  }, true);
  $$('.cover img').forEach(img => { if (img.complete && !img.naturalWidth) img.closest('.cover').classList.add('none'); });
  $$('.cover img').forEach(img => img.addEventListener('load', () => { if (!img.naturalWidth) img.closest('.cover').classList.add('none'); }));

  // copy buttons: data-copy="#id" copies that element's text; data-copy-text copies the attribute
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text.trim()); return true; }
    catch (e) {
      const ta = document.createElement('textarea'); ta.value = text.trim(); document.body.append(ta); ta.select();
      let ok = false; try { ok = document.execCommand('copy'); } catch (e2) {} ta.remove(); return ok;
    }
  }
  function tick(b, ok) {                              // icon buttons show a tick instead of a text note
    const old = b.innerHTML, lab = b.getAttribute('aria-label');
    b.innerHTML = ok ? '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 10.5l4 4 8-9"/></svg>' : '!';
    b.setAttribute('aria-label', ok ? 'Copied' : 'Copy failed'); b.classList.add('done');
    setTimeout(() => { b.innerHTML = old; b.setAttribute('aria-label', lab); b.classList.remove('done'); }, 1600);
  }
  // share links: make the link, copy it, and show it under the file so it can be copied by hand too
  $$('.share-form').forEach(f => f.addEventListener('submit', async ev => {
    ev.preventDefault();
    const b = f.querySelector('button'); b.disabled = true;
    try {
      const r = await fetch(f.action, { method: 'POST', body: new FormData(f), headers: { Accept: 'application/json' } });
      if (!r.ok) throw new Error(await r.text());
      const j = await r.json(), url = location.origin + j.path;
      const ok = await copyText(url); tick(b, ok);
      const li = f.closest('li') || f.parentElement;
      li.querySelector('.share-out')?.remove();
      const out = document.createElement('div'); out.className = 'share-out'; out.setAttribute('role', 'status');
      out.innerHTML = '<span></span><input type="text" readonly aria-label="Share link">';
      out.querySelector('span').textContent = (ok ? 'Link copied' : 'Share link') + ` · works until ${j.expires} · shown only now`;
      const inp = out.querySelector('input'); inp.value = url; inp.addEventListener('focus', () => inp.select());
      li.append(out); if (!ok) inp.focus();
    } catch (e) { tick(b, false); }
    b.disabled = false;
  }));
  $$('[data-copy],[data-copy-text]').forEach(b => b.addEventListener('click', async () => {
    const text = b.dataset.copyText ?? $(b.dataset.copy)?.innerText ?? '';
    const ok = await copyText(text);
    if (b.classList.contains('icon-btn')) { tick(b, ok); return; }
    const note = document.createElement('span'); note.className = 'copied'; note.setAttribute('role', 'status');
    note.textContent = ok ? 'Copied' : 'Copy failed';
    b.after(note); setTimeout(() => note.remove(), 1800);
  }));

  // a whole area that clicks its button (the reference block copies on click), but links inside still work
  $$('[data-click="button"]').forEach(el => el.addEventListener('click', e => {
    if (e.target.closest('a,button') || getSelection().toString()) return;
    $('button', el)?.click();
  }));

  // review queue: editing a row's field ticks that row
  $$('form.review [data-row]').forEach(tr => tr.addEventListener('input', e => {
    if (!e.target.matches('.rv-cb')) { const cb = $('.rv-cb', tr); if (cb) cb.checked = true; }
  }));
  $$('[data-confirm-btn]').forEach(b => b.addEventListener('click', e => { if (!confirm(b.dataset.confirmBtn)) e.preventDefault(); }));

  // confirmations: <form data-confirm="Question?">
  $$('form[data-confirm]').forEach(f => f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));

  // select-all for checkbox tables
  $$('[data-checkall]').forEach(cb => cb.addEventListener('change', () => $$(cb.dataset.checkall).forEach(x => x.checked = cb.checked)));

  // live status of background jobs (settings)
  const jobBox = $('#jobs');
  if (jobBox) {
    const poll = async () => {
      try {
        const r = await fetch('/settings/jobs.json', { credentials: 'same-origin' });
        const s = await r.json();
        const names = Object.keys(s);
        jobBox.innerHTML = names.length ? names.map(n => {
          const j = s[n];
          const st = j.running ? `running ${j.progress || ''}` : `${j.message || ''} · ${j.finished || ''}`;
          return `<div class="job"><b>${n}</b> · ${st.replace(/</g, '&lt;')}</div>`;
        }).join('') : '<div class="job">No jobs run since the app started.</div>';
        if (names.some(n => s[n].running)) setTimeout(poll, 2000);
      } catch (e) {}
    };
    poll();
    $$('form.job-form').forEach(f => f.addEventListener('submit', () => setTimeout(poll, 800)));
  }
})();
