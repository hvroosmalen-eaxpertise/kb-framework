/*
 * "Ask the KB" chat widget for kb-framework KBs (MkDocs Material).
 *
 * Talks to the local chat API started with
 *     python <kb-framework>/pipeline/chat.py --kb <kb> serve
 * The API address comes from window.KB_CHAT.api (set in the KB's
 * docs/assets/javascripts/kb-chat-config.js, loaded before this file);
 * default http://localhost:8001.
 *
 * The widget is only shown when the site itself is served locally (localhost,
 * 127.0.0.1), because the API runs on the user's own machine. Set
 * window.KB_CHAT.always = true to show it everywhere.
 *
 * The last 50 messages are kept in localStorage per KB, so a conversation
 * survives page loads. Clear empties it; the up and down arrow keys recall
 * earlier questions. Errors are shown but not saved.
 */
(function () {
  'use strict';

  const CFG = Object.assign({ api: 'http://localhost:8001', always: false }, window.KB_CHAT || {});
  const API = CFG.api.replace(/\/+$/, '');
  const LOCAL_HOSTS = ['localhost', '127.0.0.1', '[::1]', ''];
  if (!CFG.always && !LOCAL_HOSTS.includes(location.hostname)) return;

  const STORAGE_KEY = 'kb-chat-v2:' + API;
  const MAX_MESSAGES = 50;
  let messages = [];
  let promptIndex = null;
  let busy = false;

  // ── Helpers ────────────────────────────────────────────────────────────────

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    if (text !== undefined) node.textContent = text;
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

  function pageHref(url) {
    return new URL(url || '', siteRoot()).href;
  }

  function loadMessages() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
      return Array.isArray(saved)
        ? saved.filter(m => m && (m.role === 'user' || m.role === 'assistant') && typeof m.text === 'string')
        : [];
    } catch (e) {
      return [];
    }
  }

  function saveMessages() {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(messages)); } catch (e) { /* in memory only */ }
  }

  function escapeHtml(text) {
    return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  /* Minimal Markdown for model answers: **bold**, *italic*, `code`, headings,
     and - / * / 1. lists. The text is escaped first, so no HTML from the model
     reaches the page. */
  function inlineMarkdown(s) {
    return s
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      .replace(/__([^_]+)__/g, '<strong>$1</strong>')
      .replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, '$1<em>$2</em>');
  }

  function renderMarkdown(text) {
    const out = [];
    let list = null;   // 'ul' | 'ol' while inside a list
    const closeList = () => { if (list) { out.push('</' + list + '>'); list = null; } };
    escapeHtml(text).split('\n').forEach(line => {
      const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
      const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
      const heading = line.match(/^\s*#{1,6}\s+(.*)$/);
      if (bullet || numbered) {
        const kind = bullet ? 'ul' : 'ol';
        if (list !== kind) { closeList(); out.push('<' + kind + '>'); list = kind; }
        out.push('<li>' + inlineMarkdown((bullet || numbered)[1]) + '</li>');
        return;
      }
      closeList();
      if (heading) out.push('<p><strong>' + inlineMarkdown(heading[1]) + '</strong></p>');
      else if (line.trim()) out.push('<p>' + inlineMarkdown(line) + '</p>');
    });
    closeList();
    return out.join('');
  }

  /* The sources the answer cites as [n]; all of them when it cites none. */
  function citedSources(text, citations) {
    if (!citations || !citations.length) return [];
    const used = new Set();
    (text.match(/\[(\d+(?:\s*,\s*\d+)*)\]/g) || []).forEach(m =>
      m.slice(1, -1).split(',').forEach(n => used.add(parseInt(n, 10))));
    const cited = citations.filter(c => used.has(c.n));
    const list = cited.length ? cited : citations;
    const seen = new Set();   // one link per page
    return list.filter(c => !seen.has(c.url) && seen.add(c.url));
  }

  // ── Widget ─────────────────────────────────────────────────────────────────

  function build() {
    const widget = el('div', { id: 'kb-chat-widget' });
    const toggle = el('button', { id: 'kb-chat-toggle', 'aria-label': 'Ask the KB', title: 'Ask the KB' });
    toggle.innerHTML = '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>';

    const panel = el('div', { id: 'kb-chat-panel', class: 'hidden' });
    const header = el('div', { class: 'kb-chat-header' });
    const title = el('span', {}, 'Ask the KB');
    const buttons = el('span');
    const clear = el('button', { id: 'kb-chat-clear', title: 'Clear saved conversation' }, 'Clear');
    const close = el('button', { id: 'kb-chat-close', 'aria-label': 'Close' }, '\u00d7');
    buttons.append(clear, close);
    header.append(title, buttons);

    const list = el('div', { id: 'kb-chat-messages', class: 'kb-chat-messages' });
    const inputArea = el('div', { class: 'kb-chat-input-area' });
    const input = el('input', { id: 'kb-chat-input', type: 'text', autocomplete: 'off',
      placeholder: 'Ask a question about this knowledge base...' });
    const send = el('button', { id: 'kb-chat-send' }, 'Send');
    send.disabled = true;
    inputArea.append(input, send);
    const status = el('div', { id: 'kb-chat-status', class: 'kb-chat-status' });

    panel.append(header, list, inputArea, status);
    widget.append(toggle, panel);
    document.body.appendChild(widget);

    const setStatus = (t) => { status.textContent = t; };

    function render(msg) {
      const div = el('div', { class: 'kb-chat-message ' + msg.role });
      if (msg.ts) div.title = new Date(msg.ts).toLocaleString();
      const bubble = el('div', { class: 'kb-chat-bubble' });
      if (msg.role === 'assistant') bubble.innerHTML = renderMarkdown(msg.text);
      else bubble.textContent = msg.text;
      div.appendChild(bubble);
      const sources = msg.role === 'assistant' ? citedSources(msg.text, msg.citations) : [];
      if (sources.length) {
        const cites = el('div', { class: 'kb-chat-citations' }, 'Sources: ');
        sources.forEach((c, i) => {
          if (i) cites.appendChild(document.createTextNode(', '));
          const a = el('a', { href: pageHref(c.url), title: c.heading ? c.title + ' - ' + c.heading : c.title },
            '[' + c.n + '] ' + c.title);
          cites.appendChild(a);
        });
        div.appendChild(cites);
      }
      list.appendChild(div);
      list.scrollTop = list.scrollHeight;
    }

    function add(role, text, citations, persist) {
      const msg = { role, text, citations: citations || [], ts: new Date().toISOString() };
      if (persist !== false) {
        messages = messages.concat(msg).slice(-MAX_MESSAGES);
        saveMessages();
      }
      render(msg);
    }

    async function checkHealth() {
      try {
        const resp = await fetch(API + '/health');
        const data = await resp.json();
        if (data.name) title.textContent = 'Ask ' + data.name;
        setStatus(data.chunks ? '' : 'The index is empty.');
      } catch (e) {
        setStatus('Chat server offline. Start it with: python kb-framework/pipeline/chat.py --kb . serve');
      }
    }

    toggle.addEventListener('click', () => {
      panel.classList.toggle('hidden');
      if (!panel.classList.contains('hidden')) { input.focus(); checkHealth(); }
    });
    close.addEventListener('click', () => panel.classList.add('hidden'));
    clear.addEventListener('click', () => {
      messages = []; saveMessages(); list.textContent = ''; setStatus('');
    });

    input.addEventListener('input', () => {
      promptIndex = null;
      send.disabled = busy || !input.value.trim();
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !send.disabled) { send.click(); return; }
      if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
      const prompts = messages.filter(m => m.role === 'user').map(m => m.text);
      if (!prompts.length) return;
      e.preventDefault();
      if (promptIndex === null) {
        if (e.key === 'ArrowDown') return;
        promptIndex = prompts.length;
      }
      promptIndex += e.key === 'ArrowUp' ? -1 : 1;
      promptIndex = Math.max(0, Math.min(promptIndex, prompts.length));
      input.value = promptIndex < prompts.length ? prompts[promptIndex] : '';
      send.disabled = busy || !input.value.trim();
    });

    send.addEventListener('click', async () => {
      const q = input.value.trim();
      if (!q || busy) return;
      add('user', q);
      input.value = '';
      promptIndex = null;
      busy = true;
      send.disabled = true;
      const started = Date.now();
      setStatus('Thinking...');
      const timer = setInterval(() =>
        setStatus('Thinking... ' + Math.round((Date.now() - started) / 1000) + 's'), 1000);
      try {
        const resp = await fetch(API + '/query', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ q })
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
        add('assistant', data.answer, data.citations);
        setStatus('');
      } catch (err) {
        const msg = err instanceof TypeError
          ? 'Chat server offline. Start it with: python kb-framework/pipeline/chat.py --kb . serve'
          : err.message;
        add('assistant', 'Error: ' + msg, [], false);
        setStatus('Error');
      } finally {
        clearInterval(timer);
        busy = false;
        send.disabled = !input.value.trim();
      }
    });

    messages = loadMessages();
    messages.forEach(render);
  }

  const style = document.createElement('style');
  style.textContent = `
    #kb-chat-widget { position: fixed; bottom: 24px; right: 24px; z-index: 1000; font-family: inherit; }
    #kb-chat-toggle { width: 56px; height: 56px; border-radius: 50%; border: none;
      background: var(--md-primary-fg-color); color: var(--md-primary-bg-color);
      cursor: pointer; box-shadow: 0 4px 12px rgba(0,0,0,0.15); display: flex; align-items: center; justify-content: center; }
    #kb-chat-toggle:hover { transform: scale(1.05); }
    #kb-chat-panel { position: absolute; bottom: 72px; right: 0; width: 400px; max-height: 560px;
      background: var(--md-default-bg-color); border: 1px solid var(--md-default-fg-color--lightest);
      border-radius: 12px; box-shadow: 0 8px 24px rgba(0,0,0,0.15); display: flex; flex-direction: column; overflow: hidden; }
    #kb-chat-panel.hidden { display: none; }
    .kb-chat-header { padding: 12px 16px; border-bottom: 1px solid var(--md-default-fg-color--lightest);
      display: flex; justify-content: space-between; align-items: center; font-weight: 600; font-size: 0.8rem; }
    .kb-chat-header button { background: none; border: none; font-size: 1.5rem; cursor: pointer; line-height: 1;
      color: var(--md-default-fg-color); }
    #kb-chat-clear { font-size: 0.7rem; margin-right: 8px; color: var(--md-default-fg-color--light); }
    #kb-chat-clear:hover { color: var(--md-default-fg-color); text-decoration: underline; }
    .kb-chat-messages { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 12px; }
    .kb-chat-message { max-width: 88%; }
    .kb-chat-message.user { align-self: flex-end; }
    .kb-chat-message.assistant { align-self: flex-start; }
    .kb-chat-bubble { padding: 10px 14px; border-radius: 16px; font-size: 0.8rem; line-height: 1.5; }
    .kb-chat-message.user .kb-chat-bubble { white-space: pre-wrap; }
    .kb-chat-bubble p { margin: 0 0 0.5em; }
    .kb-chat-bubble p:last-child { margin-bottom: 0; }
    .kb-chat-bubble ul, .kb-chat-bubble ol { margin: 0 0 0.5em; padding-left: 1.4em; }
    .kb-chat-bubble li { margin: 0.15em 0; }
    .kb-chat-bubble code { font-size: 0.85em; }
    .kb-chat-message.user .kb-chat-bubble { background: var(--md-primary-fg-color); color: var(--md-primary-bg-color); border-bottom-right-radius: 4px; }
    .kb-chat-message.assistant .kb-chat-bubble { background: var(--md-code-bg-color); color: var(--md-code-fg-color); border-bottom-left-radius: 4px; }
    .kb-chat-citations { margin-top: 6px; font-size: 0.7rem; color: var(--md-default-fg-color--light); }
    .kb-chat-citations a { color: var(--md-primary-fg-color); text-decoration: none; }
    .kb-chat-citations a:hover { text-decoration: underline; }
    .kb-chat-input-area { padding: 12px; border-top: 1px solid var(--md-default-fg-color--lightest); display: flex; gap: 8px; }
    #kb-chat-input { flex: 1; padding: 8px 12px; border: 1px solid var(--md-default-fg-color--lightest); border-radius: 20px;
      background: var(--md-default-bg-color); color: var(--md-default-fg-color); font-size: 0.8rem; }
    #kb-chat-input:focus { outline: none; border-color: var(--md-primary-fg-color); }
    #kb-chat-send { padding: 8px 16px; border: none; border-radius: 20px; background: var(--md-primary-fg-color);
      color: var(--md-primary-bg-color); cursor: pointer; font-size: 0.8rem; }
    #kb-chat-send:disabled { opacity: 0.5; cursor: not-allowed; }
    .kb-chat-status { padding: 4px 16px 8px; font-size: 0.7rem; color: var(--md-default-fg-color--light); min-height: 20px; }
    @media (max-width: 480px) { #kb-chat-panel { width: calc(100vw - 48px); right: -12px; } }
  `;
  document.head.appendChild(style);

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', build);
  } else {
    build();
  }
})();
