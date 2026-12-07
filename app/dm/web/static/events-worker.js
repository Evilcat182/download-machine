// One /api/events stream for all Download Machine tabs of this browser (see
// the live connection in notify.js). Every tab connects a port; new tabs get
// the last state right away, the stream closes when the last tab is gone.
const TOPICS = ['hello', 'log', 'notify', 'downloads', 'progress', 'stack', 'jd', 'vpn', 'grabber', 'toggles', 'plex', 'library', 'metadata', 'encode', 'notifications'];
const REPLAY = new Set(['downloads', 'progress', 'stack', 'jd', 'vpn', 'grabber', 'toggles', 'plex', 'library', 'metadata', 'encode', 'notifications']);
const ports = new Set();
let last = {};
let es = null;
let open = false;

function broadcast(msg) {
  for (const port of ports) {
    try { port.postMessage(msg); } catch (e) { ports.delete(port); }
  }
}

function connect() {
  es = new EventSource('/api/events');
  TOPICS.forEach(topic => es.addEventListener(topic, ev => {
    let data;
    try { data = JSON.parse(ev.data); } catch (e) { return; }
    if (REPLAY.has(topic)) last[topic] = data;
    broadcast({ type: 'event', topic, data });
  }));
  es.addEventListener('open', () => { open = true; broadcast({ type: 'state', state: 'open' }); });
  es.addEventListener('error', () => {
    open = false;
    broadcast({ type: 'state', state: 'error' });
    // EventSource retries a dropped stream by itself, but gives up for good on
    // an error answer (nginx's 502 while Download Machine restarts): start over
    if (es && es.readyState === EventSource.CLOSED) {
      const dead = es;
      setTimeout(() => { if (es === dead && ports.size) connect(); }, 3000);
    }
  });
}

function join(port) {
  ports.add(port);
  if (!es) connect();  // the server sends hello and the current state to everyone
  else if (open) port.postMessage({ type: 'replay', events: [['hello', {}], ...Object.entries(last)] });
}

function leave(port) {
  ports.delete(port);
  if (!ports.size && es) { es.close(); es = null; open = false; last = {}; }
}

onconnect = e => {
  const port = e.ports[0];
  port.onmessage = m => { if (m.data === 'bye') leave(port); else if (m.data === 'hi') join(port); };
  port.start();
  join(port);
};
