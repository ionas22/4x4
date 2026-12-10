// Utilitare UI: formatare, toast-uri, modale, grafice SVG, cadran termostat.
import { icon } from './icons.js';

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

export function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
export const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
export const fmt1 = (v, d = '—') => (isNum(v) ? v.toFixed(1) : d);
export const fmt0 = (v, d = '—') => (isNum(v) ? Math.round(v).toString() : d);

let TZ = 'Europe/Bucharest';
export function setTimezone(tz) { if (tz) TZ = tz; }
export function getTimezone() { return TZ; }

export function parseIso(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function fmtTime(iso) {
  const d = typeof iso === 'string' ? parseIso(iso) : iso;
  if (!d) return '—';
  return new Intl.DateTimeFormat('ro-RO', { hour: '2-digit', minute: '2-digit', timeZone: TZ }).format(d);
}

export function fmtDate(iso, opts = { day: '2-digit', month: '2-digit', year: '2-digit' }) {
  const d = typeof iso === 'string' ? parseIso(iso) : iso;
  if (!d) return '—';
  return new Intl.DateTimeFormat('ro-RO', { ...opts, timeZone: TZ }).format(d);
}

export function localParts(date = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(date);
  const o = {};
  for (const p of parts) o[p.type] = p.value;
  return { y: +o.year, m: +o.month, d: +o.day, hh: +o.hour, mm: +o.minute, key: `${o.year}-${o.month}-${o.day}` };
}

/** Convertește o dată/oră locală (în fusul panoului) în ISO UTC. */
export function localToIso(y, m, d, hh, mm) {
  const guess = Date.UTC(y, m - 1, d, hh, mm);
  const p = localParts(new Date(guess));
  const asUtc = Date.UTC(p.y, p.m - 1, p.d, p.hh, p.mm);
  return new Date(guess - (asUtc - guess)).toISOString();
}

export function relTime(iso) {
  const d = parseIso(iso);
  if (!d) return '—';
  const s = Math.round((Date.now() - d.getTime()) / 1000);
  const abs = Math.abs(s);
  const fut = s < 0;
  let txt;
  if (abs < 45) txt = 'câteva secunde';
  else if (abs < 3600) txt = `${Math.round(abs / 60)} min`;
  else if (abs < 86400) txt = `${Math.round(abs / 3600)} h`;
  else txt = `${Math.round(abs / 86400)} zile`;
  return fut ? `în ${txt}` : `acum ${txt}`;
}

export function fmtDuration(min) {
  if (!isNum(min)) return '—';
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  return h ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m`;
}

export function dueLabel(iso) {
  const d = parseIso(iso);
  if (!d) return { text: 'Fără termen', cls: '' };
  const now = new Date();
  const today = localParts(now).key;
  const tomorrow = localParts(new Date(now.getTime() + 86400000)).key;
  const k = localParts(d).key;
  const t = fmtTime(d);
  let text;
  if (k === today) text = `Azi, ${t}`;
  else if (k === tomorrow) text = `Mâine, ${t}`;
  else text = `${fmtDate(d, { weekday: 'short', day: 'numeric', month: 'short' })}, ${t}`;
  const diff = d.getTime() - now.getTime();
  const cls = diff < 0 ? 'overdue' : diff < 3 * 3600 * 1000 ? 'soon' : '';
  return { text: diff < 0 ? `Întârziat · ${text}` : text, cls };
}

export const PROFILE_LABELS = { senior: 'Senior', child: 'Copil', caregiver: 'Îngrijitor' };

export const RULE_LABELS = {
  gas_threshold: 'Gaz MQ-2',
  pir_requires_rfid_window_sec: 'Mișcare fără RFID',
  inactivity_seconds: 'Inactivitate',
  node_watchdog: 'Nod offline',
  node_watchdog_recovered: 'Nod reconectat',
  vision_person: 'Cameră',
  comfort_temp_low: 'Confort · temperatură',
  comfort_temp_high: 'Confort · temperatură',
  comfort_hum_low: 'Confort · umiditate',
  comfort_hum_high: 'Confort · umiditate',
  reminder: 'Memento',
  medication_due: 'Medicament',
  medication_missed: 'Medicament ratat',
  medication_taken: 'Medicament luat',
  panel_login: 'Deblocare panou',
  person_added: 'Persoană nouă',
  person_removed: 'Persoană ștearsă',
  profile_changed: 'Profil',
  demo_mode_changed: 'Mod demo',
  policy_changed: 'Notificări',
  manual_snapshot: 'Snapshot',
  acknowledge: 'Confirmare',
};
export const ruleLabel = (r) => RULE_LABELS[r] || String(r || '').replace(/_/g, ' ');

// ------------------------------------------------------------------ Toasts
export function toast(message, kind = 'info', ms = 4200) {
  const host = $('#toasts');
  if (!host) return;
  const ic = { info: 'info', ok: 'check', warning: 'alert', critical: 'alert', error: 'alert' }[kind] || 'info';
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.innerHTML = `${icon(ic)}<div>${esc(message)}</div>`;
  host.appendChild(el);
  while (host.children.length > 3) host.firstChild.remove();
  setTimeout(() => el.remove(), ms);
}

export async function guard(promise, okMsg) {
  try {
    const r = await promise;
    if (okMsg) toast(okMsg, 'ok', 2500);
    return r;
  } catch (e) {
    toast(e.message || 'Eroare necunoscută', 'error');
    throw e;
  }
}

// ------------------------------------------------------------------ Modal
export function openModal(html, onMount) {
  const root = $('#modal-root');
  root.innerHTML = `<div class="modal-backdrop"><div class="modal">${html}</div></div>`;
  const backdrop = root.firstElementChild;
  const close = () => {
    root.innerHTML = '';
    document.dispatchEvent(new CustomEvent('osk:hide'));
  };
  backdrop.addEventListener('pointerdown', (e) => { if (e.target === backdrop) close(); });
  onMount?.(backdrop.firstElementChild, close);
  return close;
}

export function confirmModal(title, text, okLabel = 'Confirmă', danger = false) {
  return new Promise((resolve) => {
    openModal(
      `<h3>${esc(title)}</h3><div class="small muted" style="line-height:1.5">${esc(text)}</div>
       <div class="foot"><button class="btn ghost" data-a="no">Anulează</button>
       <button class="btn ${danger ? 'danger' : 'primary'}" data-a="yes">${esc(okLabel)}</button></div>`,
      (m, close) => {
        m.addEventListener('click', (e) => {
          const a = e.target.closest('[data-a]')?.dataset.a;
          if (!a) return;
          close();
          resolve(a === 'yes');
        });
      },
    );
  });
}

// ------------------------------------------------------------- Controale
export function switchHtml(on, extra = '') {
  return `<span class="switch ${on ? 'on' : ''} ${extra}"></span>`;
}

export function selectHtml(name, options, value) {
  return `<span class="select-wrap"><select data-name="${esc(name)}">${options
    .map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(value) ? 'selected' : ''}>${esc(l)}</option>`)
    .join('')}</select>${icon('chevronDown')}</span>`;
}

export function segHtml(name, options, value, cls = '') {
  return `<div class="seg ${cls}" data-seg="${esc(name)}">${options
    .map(([v, l, ic]) => `<button type="button" data-v="${esc(v)}" class="${String(v) === String(value) ? 'active' : ''}">${ic ? icon(ic) : ''}${esc(l)}</button>`)
    .join('')}</div>`;
}

/** Stepper numeric atingere-prietenos (fără tastatură). */
export function stepperHtml(name, value, unit = '') {
  return `<div class="stepper" data-stepper="${esc(name)}"><button type="button" data-d="-1">−</button><span class="val">${esc(value)}${unit}</span><button type="button" data-d="1">+</button></div>`;
}

// ---------------------------------------------------------------- Grafice
export const PALETTE = ['#ff8a1f', '#ff3f81', '#9a4dff', '#23b4ff', '#8be33c', '#27d7c7', '#ffd13b'];

/** Grafic cu bare în stilul designului (bare rotunjite, grilă discretă, etichetă pe bara selectată). */
export function barChartSvg({ values, labels, selected, unit = '', min = null, max = null, w = 300, h = 160 }) {
  const padL = 30, padR = 8, padT = 24, padB = 26;
  const finite = values.filter(isNum);
  const lo = min ?? Math.min(...finite);
  const hi = max ?? Math.max(...finite);
  const span = hi - lo || 1;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;
  const n = values.length;
  const slot = innerW / n;
  const bw = Math.min(26, slot * 0.55);
  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const y = padT + (innerH * i) / 4;
    const v = hi - (span * i) / 4;
    grid += `<line x1="${padL}" x2="${w - padR}" y1="${y}" y2="${y}" style="stroke:rgba(var(--tint),.08)"/>`;
    grid += `<text x="${padL - 6}" y="${y + 3}" style="fill:rgba(var(--tint),.55)" font-size="8" text-anchor="end">${Math.round(v * 10) / 10}</text>`;
  }
  for (let i = 0; i <= n; i++) {
    const x = padL + slot * i;
    grid += `<line x1="${x}" x2="${x}" y1="${padT}" y2="${h - padB}" style="stroke:rgba(var(--tint),.05)"/>`;
  }
  let bars = '';
  let tip = '';
  values.forEach((v, i) => {
    const color = PALETTE[i % PALETTE.length];
    const cx = padL + slot * i + slot / 2;
    const sel = i === selected;
    if (isNum(v)) {
      const bh = Math.max(6, ((v - lo) / span) * innerH * 0.92 + innerH * 0.08);
      const y = padT + innerH - bh;
      bars += `<rect x="${cx - bw / 2}" y="${y}" width="${bw}" height="${bh}" rx="${bw / 2.4}" fill="${color}" opacity="${sel || selected == null ? 1 : 0.85}">
        </rect><rect x="${cx - bw / 2}" y="${y}" width="${bw}" height="${bh}" rx="${bw / 2.4}" fill="url(#barShine)"/>`;
      if (sel) {
        const label = `${Math.round(v * 10) / 10}${unit}`;
        const tw = label.length * 5.4 + 16;
        tip = `<g><rect x="${cx - tw / 2}" y="${Math.max(2, y - 22)}" width="${tw}" height="16" rx="8" style="fill:var(--solid)"/>
          <text x="${cx}" y="${Math.max(2, y - 22) + 11}" style="fill:var(--text)" font-size="8" font-weight="600" text-anchor="middle">${esc(label)}</text></g>`;
      }
    }
    bars += `<rect data-i="${i}" x="${cx - slot / 2}" y="0" width="${slot}" height="${h}" fill="transparent"/>`;
    bars += `<text x="${cx}" y="${h - 9}" fill="${color}" font-size="8.5" font-weight="600" text-anchor="middle">${esc(labels[i])}</text>`;
    if (sel) bars += `<rect x="${cx - 9}" y="${h - 3}" width="18" height="2" rx="1" fill="${color}"/>`;
  });
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
    <defs><linearGradient id="barShine" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity=".18"/><stop offset=".5" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>
    <rect x="0" y="${h - padB + 4}" width="${w}" height="${padB}" style="fill:rgba(var(--tint),.03)"/>
    ${grid}${bars}${tip}</svg>`;
}

/** Grafic linie multi-serie, cu bandă opțională (ex. zona de confort). */
export function lineChartSvg({ series, xLabels = [], band = null, w = 600, h = 190, yMin = null, yMax = null }) {
  const padL = 32, padR = 12, padT = 12, padB = 22;
  const all = series.flatMap((s) => s.values.filter(isNum));
  if (band) all.push(band[0], band[1]);
  if (!all.length) return '';
  let lo = yMin ?? Math.floor(Math.min(...all) - 1);
  let hi = yMax ?? Math.ceil(Math.max(...all) + 1);
  if (hi - lo < 2) { hi += 1; lo -= 1; }
  const n = Math.max(...series.map((s) => s.values.length));
  const X = (i) => padL + ((w - padL - padR) * i) / Math.max(1, n - 1);
  const Y = (v) => padT + (h - padT - padB) * (1 - (v - lo) / (hi - lo));
  let out = '';
  for (let i = 0; i <= 4; i++) {
    const v = lo + ((hi - lo) * i) / 4;
    out += `<line x1="${padL}" x2="${w - padR}" y1="${Y(v)}" y2="${Y(v)}" style="stroke:rgba(var(--tint),.08)"/>`;
    out += `<text x="${padL - 6}" y="${Y(v) + 3}" fill="#5d6069" font-size="9" text-anchor="end">${Math.round(v)}</text>`;
  }
  if (band) {
    out += `<rect x="${padL}" y="${Y(band[1])}" width="${w - padL - padR}" height="${Y(band[0]) - Y(band[1])}" fill="rgba(139,227,60,.06)" stroke="rgba(139,227,60,.18)" stroke-dasharray="3 4"/>`;
  }
  const step = Math.max(1, Math.ceil(xLabels.length / 8));
  xLabels.forEach((l, i) => {
    if (i % step === 0) out += `<text x="${X(i)}" y="${h - 6}" fill="#5d6069" font-size="9" text-anchor="middle">${esc(l)}</text>`;
  });
  series.forEach((s, si) => {
    let d = '';
    let area = '';
    let started = false;
    let firstX = 0, lastX = 0;
    s.values.forEach((v, i) => {
      if (!isNum(v)) { started = false; return; }
      d += `${started ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)} `;
      if (!area) firstX = X(i);
      area += `${area ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)} `;
      lastX = X(i);
      started = true;
    });
    if (s.fill && area) {
      out += `<defs><linearGradient id="lf${si}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${s.color}" stop-opacity=".28"/><stop offset="1" stop-color="${s.color}" stop-opacity="0"/></linearGradient></defs>`;
      out += `<path d="${area}L${lastX} ${h - padB} L${firstX} ${h - padB} Z" fill="url(#lf${si})"/>`;
    }
    out += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>`;
  });
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${out}</svg>`;
}

// ------------------------------------------------------ Cadran termostat
const DIAL_MIN = 10, DIAL_MAX = 30, A0 = 135, SWEEP = 270;

function polar(cx, cy, r, deg) {
  const a = ((deg - 90) * Math.PI) / 180;
  return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
}

function arcPath(cx, cy, r, d0, d1) {
  const [x0, y0] = polar(cx, cy, r, d0);
  const [x1, y1] = polar(cx, cy, r, d1);
  const large = d1 - d0 > 180 ? 1 : 0;
  return `M${x0} ${y0} A${r} ${r} 0 ${large} 1 ${x1} ${y1}`;
}

const valToDeg = (v) => A0 + 90 + ((clamp(v, DIAL_MIN, DIAL_MAX) - DIAL_MIN) / (DIAL_MAX - DIAL_MIN)) * SWEEP;

/** SVG-ul cadranului; unghiurile încep de la stânga-jos (10°) și urcă în sens orar până la dreapta-jos (30°). */
export function dialSvg(target, current, size = 214) {
  const c = size / 2;
  const rTicks = c - 4;
  const rArc = c - 26;
  let ticks = '';
  for (let i = 0; i <= 60; i++) {
    const deg = A0 + 90 + (SWEEP * i) / 60;
    const major = i % 15 === 0;
    const [x0, y0] = polar(c, c, rTicks, deg);
    const [x1, y1] = polar(c, c, rTicks - (major ? 9 : 5), deg);
    ticks += `<line x1="${x0}" y1="${y0}" x2="${x1}" y2="${y1}" style="stroke:rgba(var(--tint),${major ? '.5' : '.2'})" stroke-width="${major ? 1.6 : 1}" stroke-linecap="round"/>`;
  }
  const lbl = (v, dx, dy) => {
    const [x, y] = polar(c, c, rTicks + 10, valToDeg(v));
    return `<text x="${x + dx}" y="${y + dy}" style="fill:rgba(var(--tint),.6)" font-size="8.5" text-anchor="middle">${v}°</text>`;
  };
  const dStart = A0 + 90;
  const dTarget = valToDeg(target);
  const [hx, hy] = polar(c, c, rArc, dTarget);
  let curMark = '';
  if (isNum(current)) {
    const [mx, my] = polar(c, c, rArc + 11, valToDeg(current));
    curMark = `<circle cx="${mx}" cy="${my}" r="3" style="fill:var(--text)" opacity=".85"/>`;
  }
  return `<svg viewBox="-12 -12 ${size + 24} ${size + 24}">
    <defs>
      <linearGradient id="dialGrad" x1="0" y1="1" x2="1" y2="0">
        <stop offset="0" stop-color="#27d7c7"/><stop offset=".35" stop-color="#23b4ff"/>
        <stop offset=".7" stop-color="#9a4dff"/><stop offset="1" stop-color="#ff3f81"/>
      </linearGradient>
      <radialGradient id="knob" cx=".4" cy=".25" r=".85"><stop offset="0" stop-color="#fff" stop-opacity=".26"/><stop offset=".6" stop-color="#fff" stop-opacity=".07"/><stop offset="1" stop-color="#fff" stop-opacity=".02"/></radialGradient>
      <linearGradient id="knobRim" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".6"/><stop offset=".5" stop-color="#fff" stop-opacity=".05"/><stop offset="1" stop-color="#fff" stop-opacity=".2"/></linearGradient>
      <filter id="glow" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="4"/></filter>
    </defs>
    ${ticks}
    ${lbl(10, -6, 4)}${lbl(20, 0, -2)}${lbl(30, 6, 4)}
    <path d="${arcPath(c, c, rArc, dStart, dStart + SWEEP)}" style="stroke:rgba(var(--tint),.12)" stroke-width="9" fill="none" stroke-linecap="round"/>
    <path d="${arcPath(c, c, rArc, dStart, Math.max(dStart + 0.5, dTarget))}" stroke="url(#dialGrad)" stroke-width="9" fill="none" stroke-linecap="round" filter="url(#glow)" opacity=".7"/>
    <path d="${arcPath(c, c, rArc, dStart, Math.max(dStart + 0.5, dTarget))}" stroke="url(#dialGrad)" stroke-width="9" fill="none" stroke-linecap="round"/>
    ${curMark}
    <circle cx="${c}" cy="${c + 4}" r="${rArc - 16}" fill="#000" opacity=".18"/>
    <circle cx="${c}" cy="${c}" r="${rArc - 16}" fill="url(#knob)" stroke="url(#knobRim)" stroke-width="1.2"/>
    <circle cx="${hx}" cy="${hy}" r="10" fill="#fff" stroke="rgba(0,0,0,.25)" stroke-width="1"/>
  </svg>`;
}

/** Atașează drag pe cadran; onChange(valoare rotunjită la 0.5). */
export function bindDial(wrap, getValue, onChange, onCommit) {
  let dragging = false;
  const toValue = (ev) => {
    const svg = wrap.querySelector('svg');
    const r = svg.getBoundingClientRect();
    const dx = ev.clientX - (r.left + r.width / 2);
    const dy = ev.clientY - (r.top + r.height / 2);
    let deg = (Math.atan2(dy, dx) * 180) / Math.PI + 90; // 0 = sus
    if (deg < 0) deg += 360;
    let rel = deg - (A0 + 90 - 360); // relativ la începutul arcului (225°)
    rel = ((rel % 360) + 360) % 360;
    if (rel > SWEEP) rel = rel > SWEEP + (360 - SWEEP) / 2 ? 0 : SWEEP;
    const v = DIAL_MIN + (rel / SWEEP) * (DIAL_MAX - DIAL_MIN);
    return Math.round(v * 2) / 2;
  };
  const svgHost = () => wrap.querySelector('svg');
  wrap.addEventListener('pointerdown', (ev) => {
    if (ev.target.closest('.dial-btn')) return;
    if (!svgHost()?.contains(ev.target)) return;
    dragging = true;
    wrap.setPointerCapture(ev.pointerId);
    onChange(toValue(ev));
  });
  wrap.addEventListener('pointermove', (ev) => { if (dragging) onChange(toValue(ev)); });
  const end = () => { if (dragging) { dragging = false; onCommit(getValue()); } };
  wrap.addEventListener('pointerup', end);
  wrap.addEventListener('pointercancel', end);
}

/** Debounce simplu. */
export function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}
