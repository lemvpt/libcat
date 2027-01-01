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

  // summary: six lines, with a link to the rest only when there is more
  const sum = $('#summary-text'), more = $('.summary-more');
  if (sum && more) {
    const fit = () => { if (sum.classList.contains('clamp')) more.hidden = sum.scrollHeight <= sum.clientHeight + 2; };
    more.addEventListener('click', () => {
      const open = !sum.classList.toggle('clamp');
      more.setAttribute('aria-expanded', String(open));
      more.textContent = open ? 'Show less' : 'Read full summary';
      if (!open) { fit(); if (sum.getBoundingClientRect().top < 0) sum.closest('section').scrollIntoView(); }
    });
    // a link hidden in the cut part gets keyboard focus: show the text around it
    sum.addEventListener('focusin', e => { if (sum.classList.contains('clamp') && e.target.offsetTop >= sum.offsetTop + sum.clientHeight) more.click(); });
    fit();
    addEventListener('resize', fit);
    document.fonts?.ready.then(fit);
  }

  // buttons that open a form further down the page
  $$('[data-toggle]').forEach(b => {
    const box = $(b.dataset.toggle);
    const flip = e => {
      e.preventDefault();
      box.hidden = !box.hidden;
      b.setAttribute('aria-expanded', String(!box.hidden));
      if (!box.hidden) box.querySelector('input:not([type=hidden])')?.focus();
    };
    b.addEventListener('click', flip);
    b.addEventListener('keydown', e => { if (e.key === ' ') flip(e); });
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
    const list = $(inp.dataset.filter), none = $('.idx-none', list), via = $('.idx-via', list);
    let turn = 0;
    inp.addEventListener('input', () => {
      const q = inp.value.trim().toLowerCase();
      const fold = s => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();   // accents don't matter
      const words = fold(q).split(/[\s,;]+/).filter(Boolean);              // in any order: "Jesper Juul" finds "Juul, Jesper"
      let shown = 0;
      $$('label, [data-item]', list).forEach(l => {
        const text = words.length ? fold(l.textContent + ' ' + (l.dataset.search || '') + ' ' + [...l.querySelectorAll('input[type=text]')].map(i => i.value).join(' ')) : '';
        l.hidden = !words.every(w => text.includes(w)) && !l.querySelector('input:checked');
        if (!l.hidden) shown++;
      });
      const show = () => {
        $$('[data-group]', list).forEach(g => g.hidden = !$('[data-item]:not([hidden])', g));
        if (none) none.hidden = shown > 0;
        const cnt = inp.dataset.filterCount && $(inp.dataset.filterCount);
        if (cnt) { const noun = cnt.dataset.noun; cnt.textContent = shown.toLocaleString('en') + ' ' + (shown === 1 ? noun : cnt.dataset.nouns || noun + 's'); }
      };
      show();
      // authors, themes, tags: when no name matches, those of the records that do
      const mine = ++turn;
      if (via) via.hidden = true;
      if (shown || !inp.dataset.find || words.join('').length < 3) return;
      none.hidden = true;
      setTimeout(async () => {
        if (mine !== turn) return;
        let names = [];
        try { const r = await fetch(inp.dataset.find + encodeURIComponent(q), { credentials: 'same-origin' }); if (r.ok) names = await r.json(); } catch (e) {}
        if (mine !== turn) return;
        const set = new Set(names.map(fold));
        $$('[data-item]', list).forEach(l => { l.hidden = !set.has(fold($('a > span', l).textContent)); if (!l.hidden) shown++; });
        via.hidden = !shown;
        show();
      }, 250);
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
  document.addEventListener('submit', e => { const q = e.target.dataset.confirm; if (q && !confirm(q)) e.preventDefault(); });
  // edit view: changing the main file drops the reading progress in the old one, so ask first
  $$('form[data-loss]').forEach(f => {
    const main = () => new FormData(f).get('primary') + '|' + $$('select[name^=role]', f).filter(s => s.value === 'primary').map(s => s.name).join();
    const was = main();
    f.addEventListener('submit', e => { if (main() !== was && !confirm('Change the main file? ' + f.dataset.loss)) e.preventDefault(); });
  });

  // back from the reader (it opens in a new tab): show the new position
  const live = '#rec-actions,.rows.reading,.side a[href="/reading"]';
  if ($('#rec-actions,.rows.reading')) document.addEventListener('visibilitychange', async () => {
    if (document.hidden) return;
    try {
      await new Promise(r => setTimeout(r, 400));                 // the reader saves as its tab is left
      const r = await fetch(location.pathname + location.search, { credentials: 'same-origin' });
      if (!r.ok || $('.rd-cb:checked')) return;             // a selection in the list is not disturbed
      const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
      const old = $$(live), now = $$(live, doc);
      if (old.length === now.length) old.forEach((el, i) => { if (el.innerHTML !== now[i].innerHTML) el.innerHTML = now[i].innerHTML; });
      $('#rd-q')?.dispatchEvent(new Event('input'));
      const forms = $$('form[action$="/main"]', doc);
      $$('form[action$="/main"]').forEach((f, i) => { if (forms[i]?.dataset.confirm) f.dataset.confirm = forms[i].dataset.confirm; });
    } catch (e) {}
  });

  // select-all for checkbox tables
  $$('[data-checkall]').forEach(cb => cb.addEventListener('change', () => $$(cb.dataset.checkall).forEach(x => { if (!cb.checked || !x.closest('[hidden]')) x.checked = cb.checked; })));

  // reading list: how many are selected; the actions wait for a selection
  const bulk = $('#rd-bulk');
  if (bulk) {
    const all = $('[data-checkall]', bulk);
    const upd = () => {
      const n = $$('.rd-cb:checked').length, shown = $$('.rd-cb').filter(x => !x.closest('[hidden]')).length;
      $('#rd-sel').textContent = n ? n + ' selected' : 'Select all';
      $$('button', bulk).forEach(b => b.disabled = !n);
      all.checked = n > 0 && n >= shown; all.indeterminate = n > 0 && n < shown;
    };
    document.addEventListener('change', e => { if (e.target === all || e.target.matches('.rd-cb')) upd(); });
    $('#rd-q')?.addEventListener('input', () => setTimeout(upd));
    addEventListener('pageshow', upd);
    upd();
  }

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
        }).join('') : '<p class="balloon">No jobs run since the app started.</p>';
        if (names.some(n => s[n].running)) setTimeout(poll, 2000);
      } catch (e) {}
    };
    poll();
    $$('form.job-form').forEach(f => f.addEventListener('submit', () => setTimeout(poll, 800)));
  }

  const csrfToken = () => ($('input[name=csrf]') || {}).value || '';
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const postJSON = (url, body) => fetch(url, { method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-CSRF': csrfToken() }, body: JSON.stringify(body) });

  // ---- Record edit view: upload a cover (saved at once, so other unsaved edits stay as they are)
  const cov = $('.cover-tools');
  if (cov) {
    const pick = $('#cover-file'), up = $('#cover-up'), rm = $('#cover-rm'), msg = $('#cover-msg'), box = $('.rec-side .cover');
    const say = (t, bad) => { msg.textContent = t; msg.hidden = !t; msg.classList.toggle('bad', !!bad); };
    const show = src => {
      const old = $('img', box); if (old) old.remove();
      box.classList.toggle('none', !src);
      if (!src) return;
      const img = new Image(); img.alt = '';
      img.onload = () => { if (!img.naturalWidth) box.classList.add('none'); };
      img.src = src; box.prepend(img);
    };
    const send = async (body, done) => {
      up.disabled = rm.disabled = true; say(body ? 'Uploading…' : '');
      try {
        const r = await fetch(cov.dataset.url, { method: 'POST', credentials: 'same-origin', body,
          headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF': csrfToken() } });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) say(d.error || 'The upload failed', true);
        else { show(d.src || cov.dataset.auto); rm.hidden = !d.src; say(done); }
      } catch (err) { say('The upload failed', true); }
      up.disabled = rm.disabled = false; pick.value = '';
    };
    up.addEventListener('click', () => pick.click());
    pick.addEventListener('change', () => {
      const f = pick.files[0];
      if (!f) return;
      if (f.size > 20 * 1024 * 1024) { say('Use an image under 20 MB', true); pick.value = ''; return; }
      send(f, 'Cover saved');
    });
    rm.addEventListener('click', () => { up.focus(); send(null, 'Uploaded cover removed'); });
  }

  // ---- Add files: drop area, uploads in pieces (each piece stays under proxy request limits)
  const drop = $('.drop');
  if (drop) {
    const input = $('#up-files'), list = $('.up-list'), done = $('.up-done');
    const queue = []; let running = false;
    const human = n => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB';
    const add = fl => { [...fl].forEach(f => {
      const li = document.createElement('li');
      li.innerHTML = `<span class="up-name">${esc(f.name)}</span> <span class="faint">${human(f.size)}</span><progress max="100" value="0"></progress><span class="up-st faint">waiting</span>`;
      list.append(li); queue.push({ f, li });
    }); if (!running) next(); };
    const next = async () => {
      const job = queue.shift();
      if (!job) { running = false; return; }
      running = true;
      const { f, li } = job, bar = $('progress', li), st = $('.up-st', li);
      const fail = msg => { li.classList.add('bad'); st.textContent = msg; };
      try {
        let r = await postJSON('/upload/start', { name: f.name, size: f.size });
        let d = await r.json();
        if (!r.ok) { fail(d.error || 'refused'); return next(); }
        const id = d.id, step = d.chunk;
        let off = 0;
        st.textContent = 'uploading';
        while (off < f.size) {
          const piece = f.slice(off, off + step);
          let ok = false;
          for (let attempt = 0; attempt < 4 && !ok; attempt++) {
            try {
              r = await fetch(`/upload/${id}/chunk?offset=${off}`, { method: 'POST', credentials: 'same-origin',
                headers: { 'X-CSRF': csrfToken(), 'Content-Type': 'application/octet-stream' }, body: piece });
              d = await r.json();
              if (r.ok) { off = d.have; ok = true; }
              else if (r.status === 409) { off = d.have; ok = true; }
              else throw new Error(d.error);
            } catch (e) { await new Promise(res => setTimeout(res, 1500 * (attempt + 1))); }
          }
          if (!ok) { await postJSON(`/upload/${id}/cancel`, {}); fail('upload failed'); return next(); }
          bar.value = Math.round(100 * off / f.size);
        }
        r = await postJSON(`/upload/${id}/finish`, {});
        d = await r.json();
        if (!r.ok) { fail(d.error || 'failed'); return next(); }
        bar.value = 100; li.classList.add('ok');
        if (d.submitted) st.textContent = 'sent for approval';   // no record this user could open
        else st.innerHTML = `uploaded · <a href="/w/${d.work}">record ${d.work}</a> is being analysed`;
        done.hidden = false;
      } catch (e) { fail('upload failed: ' + e.message); }
      next();
    };
    input.addEventListener('change', () => { add(input.files); input.value = ''; });
    $('label[for=up-files]', drop).addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
    ['dragenter', 'dragover'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add('over'); }));
    ['dragleave', 'drop'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.remove('over'); }));
    drop.addEventListener('drop', e => add(e.dataTransfer.files));
    window.addEventListener('beforeunload', e => { if (running) { e.preventDefault(); e.returnValue = ''; } });
  }

  // ---- Permissions: one that needs another can only be ticked with it
  const needy = $$('input[data-needs]');
  if (needy.length) {
    const sync = () => { for (let i = 0; i < 3; i++) needy.forEach(x => {     // a few rounds: a needed one may itself need another
      const on = $(`input[name=perm][value="${x.dataset.needs}"]`)?.checked;
      x.disabled = !on; if (!on) x.checked = false;
    }); };
    needy[0].form.addEventListener('change', sync); sync();
  }

  // ---- Imports: a row's own buttons act on that row only; the page refreshes while files are being worked on
  const impForm = $('#imp-form');
  if (impForm) {
    $$('[data-only]', impForm).forEach(b => b.addEventListener('click', () => {
      $$('.imp-cb', impForm).forEach(cb => cb.checked = cb.value === b.dataset.only);
      if (b.dataset.target) $('input[name=target]', impForm).value = b.dataset.target;
    }));
    // edit several at once: the form shows what the selected records have in common
    const edit = $('#imp-edit'), btn = $('#imp-edit-btn'), all = $('[data-checkall]', impForm);
    const boxes = () => $$('.imp-cb:not(:disabled)', impForm), picked = () => $$('.imp-cb[data-now]:checked', impForm);
    const open = on => { edit.hidden = !on; btn.setAttribute('aria-expanded', on); };
    const upd = () => {
      const sel = picked(), n = boxes().filter(x => x.checked).length;
      $('#imp-n').textContent = n ? n + ' selected' : 'Select all';
      all.checked = n > 0 && n === boxes().length; all.indeterminate = n > 0 && n < boxes().length;
      btn.disabled = !sel.length;
      $$('button[value=approve]:not([data-only]),button[value=reject]:not([data-only])', impForm).forEach(b => b.disabled = !n);
      $('#h-bulk').textContent = `Edit ${sel.length} selected`;
      $('#imp-apply').textContent = `Apply to ${sel.length} ${sel.length === 1 ? 'import' : 'imports'}`;
      $('#imp-apply').disabled = !sel.length;
      const now = sel.map(x => JSON.parse(x.dataset.now));
      $$('[data-k]', edit).forEach(el => {
        const vals = [...new Set(now.map(v => String(v[el.dataset.k])))];
        const text = vals.length > 1 ? 'different values' : vals[0] || '';
        if (el.tagName === 'SELECT') el.options[0].textContent = text ? `Leave as is (${text})` : 'Leave as is';
        else el.placeholder = text;
      });
    };
    impForm.addEventListener('change', upd);
    btn.addEventListener('click', () => { open(edit.hidden); if (!edit.hidden) { edit.scrollIntoView({ block: 'nearest' }); $('#b-authors').focus({ preventScroll: true }); } });
    $('#imp-cancel').addEventListener('click', () => { edit.reset(); $('#b-themes-n').textContent = ''; open(false); btn.focus(); });
    edit.addEventListener('change', () => { const n = $$('input[name=theme]:checked', edit).length; $('#b-themes-n').textContent = n ? n + ' chosen' : ''; });
    edit.addEventListener('submit', () => {
      $$('input[name=id]', edit).forEach(x => x.remove());
      picked().forEach(x => { const i = document.createElement('input'); i.type = 'hidden'; i.name = 'id'; i.value = x.value; edit.append(i); });
    });
    addEventListener('pageshow', upd);
    upd();
  }
  const busyBox = $('.imports[data-busy]');
  if (busyBox) {
    let last = null;
    const tick = async () => {
      try {
        const s = JSON.stringify(await (await fetch('/settings/imports.json', { credentials: 'same-origin' })).json());
        if (last !== null && s !== last && !$$('.imp-cb:checked').length && $('#imp-edit')?.hidden !== false) return location.reload();
        last = s;
      } catch (e) {}
      setTimeout(tick, 3000);
    };
    tick();
  }

  // ---- Fill from reference (record edit view): look up, compare, then fill the form; nothing is saved here
  const fill = $('.fill-form');
  if (fill) {
    const out = $('.fill-out'), form = $('#edit-form');
    fill.addEventListener('submit', async e => {
      e.preventDefault();
      const q = $('#fill-q').value.trim();
      if (!q) return;
      out.hidden = false; out.innerHTML = '<p class="muted">Looking up…</p>';
      try {
        const r = await postJSON(fill.dataset.url, { ref: q });
        const d = await r.json();
        if (!r.ok) { out.innerHTML = `<p class="balloon err">${esc(d.error || 'Nothing found')}</p>`; return; }
        out.innerHTML = `<p class="muted">Found in ${esc(d.source)}. Tick what to use.</p>
          <div class="tbl-wrap"><table class="tbl fill-tbl"><thead><tr><th></th><th>Field</th><th>Found</th><th>Now</th></tr></thead><tbody>
          ${d.fields.map(x => `<tr><td><input type="checkbox" value="${esc(x.key)}" ${String(x.new) !== String(x.cur) ? 'checked' : ''} aria-label="Use ${esc(x.label)}"></td>
            <td class="nw">${esc(x.label)}</td><td class="wrap pre">${esc(x.new)}</td><td class="wrap pre faint">${esc(x.cur) || '—'}</td></tr>`).join('')}
          </tbody></table></div>
          <div class="ctl-row"><button type="button" class="btn small" data-fill="empty">Fill empty fields</button>
          <button type="button" class="btn small ghost" data-fill="all">Replace ticked fields</button></div>`;
        $$('[data-fill]', out).forEach(b => b.addEventListener('click', () => {
          let n = 0;
          $$('tbody tr', out).forEach((tr, i) => {
            const x = d.fields[i], cb = $('input', tr);
            if (!cb.checked) return;
            const el = form.elements[x.key];
            if (!el) return;
            if (el.type === 'checkbox') { if (b.dataset.fill === 'all' || !el.checked) { el.checked = !!x.new; n++; } return; }
            if (b.dataset.fill === 'empty' && String(el.value).trim()) return;
            el.value = x.new; n++;
            el.dispatchEvent(new Event('input', { bubbles: true }));
          });
          b.closest('.ctl-row').insertAdjacentHTML('beforeend', `<span class="muted">${n} field${n === 1 ? '' : 's'} filled: check, then Save.</span>`);
        }));
      } catch (err) { out.innerHTML = '<p class="balloon err">The lookup failed.</p>'; }
    });
  }
})();
