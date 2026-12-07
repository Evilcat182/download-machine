// Shared by every page: the one live connection (/api/events) and notifications
// (pop-ups plus the bell list in the top bar).
(function () {
  // ── Live connection ────────────────────────────────────────────────────────
  // One /api/events stream per browser, shared by all its Download Machine tabs
  // through a SharedWorker (/static/events-worker.js): browsers allow only 6
  // connections per server and every stream holds one for good, so a few open
  // tabs would stall all other requests and pages would hang. Browsers without
  // SharedWorker (Chrome on Android) open one stream per tab.
  const TOPICS = ['hello', 'log', 'notify', 'downloads', 'progress', 'stack', 'jd', 'vpn', 'grabber', 'toggles', 'plex', 'library', 'metadata', 'encode', 'notifications'];
  const listeners = {};                 // topic -> [fn]
  const stateFns = { open: [], error: [] };

  function dispatch(topic, data) {
    (listeners[topic] || []).forEach(fn => {
      try { fn(data); } catch (e) { console.error(`Live update '${topic}' failed:`, e); }
    });
  }
  function emitState(kind) { stateFns[kind].forEach(fn => { try { fn(); } catch (e) { console.error(e); } }); }

  function ownStream() {
    const es = new EventSource('/api/events');
    TOPICS.forEach(topic => es.addEventListener(topic, ev => {
      let data;
      try { data = JSON.parse(ev.data); } catch (e) { return; }
      dispatch(topic, data);
    }));
    es.addEventListener('open', () => emitState('open'));
    es.addEventListener('error', () => {
      emitState('error');
      if (es.readyState === EventSource.CLOSED) setTimeout(ownStream, 3000);  // gave up on an error answer
    });
  }

  let shared = null;
  if ('SharedWorker' in window) {
    try { shared = new SharedWorker('/static/events-worker.js?v=7', { name: 'dm-events' }); } catch (e) { shared = null; }
  }
  if (shared) {
    const port = shared.port;
    let opened = false, fallback = false;
    port.addEventListener('message', ({ data: m }) => {
      if (fallback) return;
      if (m.type === 'event') { opened = true; dispatch(m.topic, m.data); }
      else if (m.type === 'replay') { opened = true; m.events.forEach(([topic, data]) => dispatch(topic, data)); }
      else if (m.type === 'state') {
        if (m.state === 'open') opened = true;
        emitState(m.state);
        // Some browsers don't let shared workers reach the network: if the
        // server answers this page, use a stream of its own
        if (m.state === 'error' && !opened) {
          fetch('/api/status').then(r => {
            if (!r.ok || opened || fallback) return;
            fallback = true;
            port.postMessage('bye');
            ownStream();
          }).catch(() => {});
        }
      }
    });
    // Messages wait until the page's scripts have registered their handlers
    if (document.readyState === 'loading') addEventListener('DOMContentLoaded', () => port.start());
    else port.start();
    addEventListener('pagehide', () => { if (!fallback) port.postMessage('bye'); });
    addEventListener('pageshow', e => { if (e.persisted && !fallback) port.postMessage('hi'); });  // back from the cache
  } else {
    ownStream();
  }

  window.dmEvents = {
    // fn(data) for every event of `topic`; errors are reported, not swallowed
    on(topic, fn) { (listeners[topic] = listeners[topic] || []).push(fn); },
    // Connection state: source.addEventListener('open' | 'error', fn)
    source: { addEventListener(kind, fn) { if (stateFns[kind]) stateFns[kind].push(fn); } },
  };

  // ── Notifications ──────────────────────────────────────────────────────────
  const SEEN_KEY = 'dm-notify-seen';
  const AUTO_HIDE = 7000;  // ms; errors stay until closed
  const ICONS = {
    success: '<path d="M20 6 9 17l-5-5"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 8h.01"/>',
    warning: '<path d="M12 3 2 20h20L12 3z"/><path d="M12 10v4"/><path d="M12 17h.01"/>',
    error: '<circle cx="12" cy="12" r="9"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
  };
  let items = [];
  let lastId = 0;
  let seen = 0;
  try { seen = parseInt(localStorage.getItem(SEEN_KEY) || '0', 10) || 0; } catch (e) {}

  const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const svg = level => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">${ICONS[level] || ICONS.info}</svg>`;
  const time = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }); };

  // Pop-up area
  const toasts = document.createElement('div');
  toasts.className = 'dm-toasts';
  toasts.setAttribute('aria-live', 'polite');
  document.body.appendChild(toasts);

  // Bell + list in the top bar
  const wrap = document.createElement('div');
  wrap.className = 'dm-bell-wrap';
  wrap.innerHTML = `
    <button class="btn btn-quiet btn-sm btn-icon dm-bell" type="button" title="Notifications" aria-label="Notifications" aria-expanded="false">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/></svg>
      <span class="dm-bell-count" hidden></span>
    </button>
    <div class="dm-panel" hidden>
      <div class="dm-panel-head"><span>Notifications</span><span class="dm-panel-acts"><button class="btn btn-quiet btn-sm" type="button" data-act="read">Mark all read</button><button class="btn btn-quiet btn-sm" type="button" data-act="clear">Clear all</button></span></div>
      <div class="dm-panel-list"><div class="dm-panel-empty">No notifications yet</div></div>
    </div>`;
  const target = document.querySelector('.topbar-actions') || document.querySelector('.topbar-inner');
  if (target) target.classList.contains('topbar-actions') ? target.prepend(wrap) : target.appendChild(wrap);
  const bell = wrap.querySelector('.dm-bell');
  const count = wrap.querySelector('.dm-bell-count');
  const panel = wrap.querySelector('.dm-panel');
  const list = wrap.querySelector('.dm-panel-list');

  function renderBell() {
    const unread = items.filter(i => i.id > seen).length;
    count.textContent = unread > 99 ? '99+' : unread;
    count.hidden = !unread;
    count.classList.toggle('err', items.some(i => i.id > seen && i.level === 'error'));
  }

  function renderList() {
    if (!items.length) { list.innerHTML = '<div class="dm-panel-empty">No notifications yet</div>'; return; }
    list.innerHTML = items.slice().reverse().map(i => `
      <div class="dm-item dm-${i.level}${i.id > seen ? ' unread' : ''}">
        <span class="dm-icon">${svg(i.level)}</span>
        <span class="dm-text"><span class="dm-title">${esc(i.title)}</span>${i.message ? `<span class="dm-msg">${esc(i.message)}</span>` : ''}</span>
        <span class="dm-time">${time(i.time)}</span>
      </div>`).join('');
  }

  function markRead() {
    seen = items.length ? items[items.length - 1].id : seen;
    try { localStorage.setItem(SEEN_KEY, String(seen)); } catch (e) {}
    renderBell();
    renderList();
  }

  function toast(i) {
    const el = document.createElement('div');
    el.className = `dm-toast dm-${i.level}`;
    el.setAttribute('role', i.level === 'error' ? 'alert' : 'status');
    el.innerHTML = `<span class="dm-icon">${svg(i.level)}</span>
      <span class="dm-text"><span class="dm-title">${esc(i.title)}</span>${i.message ? `<span class="dm-msg">${esc(i.message)}</span>` : ''}</span>
      <button class="dm-close" type="button" aria-label="Close">×</button>`;
    const close = () => { el.classList.add('out'); setTimeout(() => el.remove(), 200); };
    el.querySelector('.dm-close').onclick = close;
    toasts.appendChild(el);
    while (toasts.childElementCount > 5) toasts.firstElementChild.remove();
    if (i.level !== 'error') setTimeout(close, AUTO_HIDE);
  }

  function add(newItems, showToast) {
    for (const i of newItems) {
      if (i.id <= lastId) continue;
      items.push(i);
      lastId = i.id;
      if (showToast) toast(i);
    }
    items = items.slice(-100);
    renderBell();
    if (!panel.hidden) renderList();
  }

  bell.addEventListener('click', e => {
    e.stopPropagation();
    panel.hidden = !panel.hidden;
    bell.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) { renderList(); markRead(); }
  });
  wrap.querySelector('[data-act="read"]').addEventListener('click', e => { e.stopPropagation(); markRead(); });
  wrap.querySelector('[data-act="clear"]').addEventListener('click', e => {
    e.stopPropagation();
    fetch('/api/notifications', { method: 'DELETE' }).catch(() => {});  // every page empties on the event
  });

  function cleared() {
    items = [];
    renderBell();
    renderList();
  }
  panel.addEventListener('click', e => e.stopPropagation());
  document.addEventListener('click', () => { panel.hidden = true; bell.setAttribute('aria-expanded', 'false'); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') panel.hidden = true; });

  // After (re)connecting the list is taken from the server again (it may have
  // been cleared meanwhile), without pop-ups; new ones pop up
  window.dmEvents.on('hello', () => {
    fetch('/api/notifications').then(r => r.json()).then(n => { items = []; lastId = 0; add(n, false); }).catch(() => {});
  });
  window.dmEvents.on('notifications', cleared);
  window.dmEvents.on('notify', i => add([i], true));
})();
