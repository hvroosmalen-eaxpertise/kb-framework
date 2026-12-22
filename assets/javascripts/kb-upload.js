/*
 * "Add a source" page for kb-framework KBs (MkDocs Material).
 *
 * Fills <div id="kb-upload"></div> with a form to add a document or a web
 * address, and a list of what is being added. Talks to the local server
 *     python <kb-framework>/pipeline/upload.py --kb <kb> serve
 * at window.KB_UPLOAD.api (set in the KB's
 * docs/assets/javascripts/kb-upload-config.js, loaded before this file);
 * default http://localhost:8005.
 *
 * On a published site (not localhost) the page only says that adding sources
 * works on the local wiki.
 */
(function () {
  'use strict';

  const CFG = Object.assign({ api: 'http://localhost:8005' }, window.KB_UPLOAD || {});
  const API = CFG.api.replace(/\/+$/, '');
  const LOCAL_HOSTS = ['localhost', '127.0.0.1', '[::1]'];
  const OFFLINE = 'The upload server is not running. Start the wiki with "mkdocs serve", or run: ' +
    'python ../kb-framework/pipeline/upload.py --kb . serve';
  const LABELS = {
    queued: 'Waiting', running: 'Working', done: 'Added', failed: 'Failed',
    'needs-ocr': 'Not readable', interrupted: 'Interrupted'
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    node.append(...children);
    return node;
  }

  /* Site root, from Material's #__config (a path relative to this page). */
  function siteRoot() {
    try {
      const cfg = JSON.parse(document.getElementById('__config').textContent);
      return new URL((cfg.base || '.') + '/', location.href);
    } catch (e) {
      return new URL('/', location.href);
    }
  }

  async function call(path, options) {
    let resp;
    try {
      resp = await fetch(API + path, options);
    } catch (e) {
      throw new Error(OFFLINE);
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.error || 'HTTP ' + resp.status);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  const postJson = (path, body) => call(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });

  function build(root) {
    if (!LOCAL_HOSTS.includes(location.hostname)) {
      root.append(el('p', { class: 'kb-upload-note' },
        'Sources can only be added on the local wiki, not on the published site.'));
      return;
    }

    let limits = { accept: ['.pdf', '.docx', '.md', '.html'], max_mb: 100 };
    const picker = el('input', { type: 'file', multiple: '', id: 'kb-upload-file' });
    const hint = el('span', { class: 'kb-upload-hint' });
    const drop = el('label', { class: 'kb-upload-drop', for: 'kb-upload-file' },
      picker, el('strong', {}, 'Choose documents'), ' or drop them here', hint);

    const address = el('input', { type: 'url', id: 'kb-upload-url', required: '',
      placeholder: 'https://', autocomplete: 'off' });
    const fetchButton = el('button', { type: 'submit', class: 'md-button md-button--primary' }, 'Add');
    const form = el('form', { class: 'kb-upload-url' },
      el('label', { for: 'kb-upload-url' }, 'Or enter a web address of an article or document'),
      el('div', {}, address, fetchButton));

    const notices = el('div', { class: 'kb-upload-notices', 'aria-live': 'polite' });
    const offline = el('p', { class: 'kb-upload-note', hidden: '' }, OFFLINE);
    const list = el('ul', { class: 'kb-upload-jobs' });
    const history = el('section', { hidden: '' }, el('h2', {}, 'Recently added'), list);
    root.append(offline, drop, form, notices, history);

    function showLimits() {
      picker.setAttribute('accept', limits.accept.join(','));
      hint.textContent = limits.accept.join(', ') + ', up to ' + limits.max_mb + ' MB';
    }

    function notice(text, action) {
      const close = el('button', { type: 'button', class: 'kb-upload-link' }, 'Dismiss');
      const box = el('div', { class: 'kb-upload-note' }, el('span', {}, text));
      if (action) {
        const run = el('button', { type: 'button', class: 'kb-upload-link' }, action.label);
        run.addEventListener('click', () => { box.remove(); action.run(); });
        box.append(run);
      }
      close.addEventListener('click', () => box.remove());
      box.append(close);
      notices.append(box);
      return box;
    }

    /* Run one request; when the source is already there, offer to replace it. */
    async function submit(label, send, overwrite) {
      const busy = el('div', { class: 'kb-upload-progress' }, label);
      notices.append(busy);
      try {
        await send(!!overwrite);
        return true;
      } catch (err) {
        const known = err.status === 409 && /already in this knowledge base/.test(err.message);
        notice(err.message, known
          ? { label: 'Add again and replace its page', run: () => submit(label, send, true) } : null);
        return false;
      } finally {
        busy.remove();
        refresh();
      }
    }

    async function addFiles(files) {
      for (const file of files) {
        const suffix = (file.name.match(/\.[^.]+$/) || [''])[0].toLowerCase();
        if (!limits.accept.includes(suffix)) {
          notice(file.name + ': this file type is not supported. Use ' + limits.accept.join(', ') + '.');
        } else if (file.size > limits.max_mb * 1024 * 1024) {
          notice(file.name + ' is larger than ' + limits.max_mb + ' MB.');
        } else {
          await submit('Uploading ' + file.name + '…', overwrite => call('/upload?name=' +
            encodeURIComponent(file.name) + (overwrite ? '&overwrite=1' : ''),
            { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file }));
        }
      }
    }

    picker.addEventListener('change', () => {
      const files = Array.from(picker.files);
      picker.value = '';
      addFiles(files);
    });
    ['dragenter', 'dragover'].forEach(t => drop.addEventListener(t, e => {
      e.preventDefault(); drop.classList.add('over');
    }));
    ['dragleave', 'drop'].forEach(t => drop.addEventListener(t, e => {
      e.preventDefault(); drop.classList.remove('over');
    }));
    drop.addEventListener('drop', e => addFiles(Array.from(e.dataTransfer.files)));

    form.addEventListener('submit', async e => {
      e.preventDefault();
      const url = address.value.trim();
      fetchButton.disabled = true;
      const ok = await submit('Downloading ' + url + '…', overwrite => postJson('/url', { url, overwrite }));
      fetchButton.disabled = false;
      if (ok && address.value.trim() === url) address.value = '';
    });

    function minutes(job) {
      const secs = Math.max(0, Math.round((Date.now() - new Date(job.started)) / 1000));
      return secs < 60 ? secs + ' s' : Math.floor(secs / 60) + ' min';
    }

    function row(job) {
      const name = job.status === 'done' && job.page
        ? el('a', { href: new URL(job.page, siteRoot()).href }, job.file) : el('span', {}, job.file);
      name.classList.add('kb-upload-name');
      const item = el('li', { class: 'kb-upload-job ' + job.status },
        name, el('span', { class: 'kb-upload-state' }, LABELS[job.status] || job.status));
      let detail = job.error || '';
      if (job.status === 'running') detail = job.step + ' (' + minutes(job) + ')';
      if (job.status === 'interrupted') detail = 'The wiki was stopped before this source was finished.';
      if (job.status === 'needs-ocr') detail = 'No readable text was found. A scanned document needs OCR first.';
      if (detail) item.append(el('span', { class: 'kb-upload-detail' }, detail));
      if (job.status === 'failed' || job.status === 'interrupted') {
        const again = el('button', { type: 'button', class: 'kb-upload-link' }, 'Try again');
        again.addEventListener('click', async () => {
          again.disabled = true;
          try { await postJson('/retry', { id: job.id }); } catch (err) { notice(err.message); }
          refresh();
        });
        item.append(again);
      }
      return item;
    }

    let timer = null;
    let shown = '';
    let online = false;
    async function refresh() {
      clearTimeout(timer);
      let wait = 10000;
      try {
        if (!online) { limits = await call('/health'); showLimits(); online = true; }
        const jobs = (await call('/jobs')).jobs;
        offline.hidden = true;
        history.hidden = !jobs.length;
        const active = jobs.some(j => j.status === 'queued' || j.status === 'running');
        if (active) wait = 2000;
        const now = JSON.stringify(jobs);
        // Redraw only on change, so a button keeps its focus; a running job shows its time.
        if (active || now !== shown) list.replaceChildren(...jobs.map(row));
        shown = now;
      } catch (err) {
        online = false;
        offline.hidden = false;
      }
      clearTimeout(timer);
      timer = setTimeout(refresh, wait);
    }

    showLimits();
    refresh();
  }

  const style = document.createElement('style');
  style.textContent = `
    #kb-upload input[type=file] { position: absolute; opacity: 0; pointer-events: none; }
    .kb-upload-drop { display: block; position: relative; padding: 2rem 1rem; text-align: center; cursor: pointer;
      border: 2px dashed var(--md-default-fg-color--lighter); border-radius: 0.4rem; }
    .kb-upload-drop:hover, .kb-upload-drop.over, .kb-upload-drop:focus-within {
      border-color: var(--md-primary-fg-color); background: var(--md-code-bg-color); }
    .kb-upload-hint { display: block; margin-top: 0.3rem; font-size: 0.7rem; color: var(--md-default-fg-color--light); }
    .kb-upload-url { margin: 1.2rem 0; }
    .kb-upload-url > div { display: flex; gap: 0.5rem; margin-top: 0.3rem; }
    .kb-upload-url input { flex: 1; min-width: 0; padding: 0.4rem 0.6rem; font: inherit; color: var(--md-default-fg-color);
      background: var(--md-default-bg-color); border: 1px solid var(--md-default-fg-color--lighter); border-radius: 0.2rem; }
    .kb-upload-url .md-button { padding: 0.4rem 1.2rem; }
    .kb-upload-url .md-button:disabled { opacity: 0.5; }
    .kb-upload-note, .kb-upload-progress { margin: 0.6rem 0; padding: 0.5rem 0.8rem; font-size: 0.75rem;
      border-left: 0.2rem solid #ff9100; background: var(--md-code-bg-color); overflow-wrap: anywhere; }
    .kb-upload-progress { border-color: var(--md-primary-fg-color); }
    .kb-upload-link { margin-right: 0.8rem; color: var(--md-typeset-a-color); cursor: pointer; text-decoration: underline; }
    .md-typeset ul.kb-upload-jobs { margin: 0; padding: 0; list-style: none; }
    .md-typeset ul.kb-upload-jobs li { display: flex; flex-wrap: wrap; gap: 0.1rem 0.8rem; align-items: baseline;
      margin: 0; padding: 0.5rem 0; border-bottom: 1px solid var(--md-default-fg-color--lightest); }
    .kb-upload-name { flex: 1; min-width: 60%; overflow-wrap: anywhere; }
    .kb-upload-state { font-size: 0.7rem; font-weight: 700; }
    .kb-upload-job.done .kb-upload-state { color: #2e7d32; }
    .kb-upload-job.failed .kb-upload-state, .kb-upload-job.needs-ocr .kb-upload-state { color: #d32f2f; }
    .kb-upload-detail { flex-basis: 100%; font-size: 0.7rem; color: var(--md-default-fg-color--light); overflow-wrap: anywhere; }
    .kb-upload-note > span { margin-right: 0.8rem; }
    .kb-upload-job .kb-upload-link { font-size: 0.7rem; }
    #kb-upload [hidden] { display: none; }
  `;

  function init() {
    const root = document.getElementById('kb-upload');
    if (!root) return;
    document.head.appendChild(style);
    build(root);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
