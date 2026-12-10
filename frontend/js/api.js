// Acces HTTP la hub și starea live primită pe WebSocket /ws.

async function request(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch { /* răspuns fără corp JSON */ }
  if (!res.ok) {
    let detail = data && data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join('; ');
    const err = new Error(detail || `Eroare ${res.status}`);
    err.status = res.status;
    if (res.status === 403 && data && data.required_level) {
      err.accessDenied = true;
      document.dispatchEvent(new CustomEvent('access:denied', { detail: data }));
    }
    throw err;
  }
  return data;
}

export const api = {
  get: (p) => request('GET', p),
  post: (p, b = {}) => request('POST', p, b),
  put: (p, b) => request('PUT', p, b),
  patch: (p, b) => request('PATCH', p, b),
  del: (p) => request('DELETE', p),
};

/** Magazin simplu de stare: ultimul snapshot WS + abonați. */
export const live = {
  state: null,
  connected: false,
  subs: new Set(),
  ws: null,
  retry: 1000,

  subscribe(fn) {
    this.subs.add(fn);
    if (this.state) fn(this.state);
    return () => this.subs.delete(fn);
  },

  emit() {
    for (const fn of this.subs) {
      try { fn(this.state); } catch (e) { console.error(e); }
    }
  },

  connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    this.ws = ws;
    ws.onopen = () => {
      this.connected = true;
      this.retry = 1000;
      this.emit();
    };
    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === 'state_snapshot' || msg.type === 'state_update') {
        this.state = msg;
        this.emit();
      }
    };
    ws.onclose = () => {
      this.connected = false;
      this.emit();
      setTimeout(() => this.connect(), this.retry);
      this.retry = Math.min(this.retry * 2, 10000);
    };
    ws.onerror = () => ws.close();
    clearInterval(this._ping);
    this._ping = setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) ws.send('ping');
    }, 20000);
  },
};
