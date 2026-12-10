// Punct de intrare: scalare scenă, bară laterală, router pe hash, banner alarmă, notificări live.
import { api, live } from './api.js';
import { icon } from './icons.js';
import { osk } from './keyboard.js';
import { homeSettings } from './settings-store.js';
import { $, esc, guard, PROFILE_LABELS, ruleLabel, setTimezone, toast } from './ui.js';

import dashboard from './pages/dashboard.js';
import climate from './pages/climate.js';
import weather from './pages/weather.js';
import alerts from './pages/alerts.js';
import notes from './pages/notes.js';
import settings from './pages/settings.js';

const PAGES = { acasa: dashboard, climat: climate, vreme: weather, alerte: alerts, notite: notes, setari: settings };
const NAV = [
  ['acasa', 'home', 'Acasă'],
  ['climat', 'thermo', 'Climat'],
  ['vreme', 'cloud', 'Vreme'],
  ['alerte', 'bell', 'Alerte'],
  ['notite', 'notes', 'Notițe'],
  ['setari', 'settings', 'Setări'],
];

const stage = $('#stage');
const pageEl = $('#page');
const sidebar = $('#sidebar');
let current = null;
let currentId = null;

// ------------------------------------------------------------ Scalare 5:3
function fit() {
  const W = 1000, H = 600;
  const s = Math.min(window.innerWidth / W, window.innerHeight / H);
  stage.style.transform = `scale(${s})`;
  // Pe ecrane exact 5:3 (kiosk 800×480) eliminăm rama decorativă.
  stage.classList.toggle('fullbleed', Math.abs(window.innerWidth / window.innerHeight - W / H) < 0.02);
}
window.addEventListener('resize', fit);
fit();

// --------------------------------------------------------------- Sidebar
function renderSidebar() {
  sidebar.innerHTML = `
    <div class="avatar" id="sb-avatar">S</div>
    <div class="avatar-name" id="sb-name">Senior</div>
    <nav class="nav">${NAV.map(([id, ic, label]) => `
      <a href="#/${id}" data-id="${id}" title="${label}" aria-label="${label}">${icon(ic)}<span class="badge hidden"></span></a>`).join('')}
    </nav>
    <div class="nav-spacer"></div>
    <div class="side-pill">
      <button id="sb-alarm" title="Confirmă alarma">${icon('shield')}</button>
      <button id="sb-conn" title="Conexiune hub">${icon('wifi')}</button>
      <button id="sb-osk" title="Tastatură pe ecran">${icon('keyboard')}</button>
    </div>`;
  $('#sb-alarm').addEventListener('click', async () => {
    const a = live.state?.alarm;
    if (a?.active) await guard(api.post('/api/acknowledge'), 'Alarmă confirmată');
    else location.hash = '#/alerte';
  });
  $('#sb-conn').addEventListener('click', () => { location.hash = '#/setari'; });
  $('#sb-osk').addEventListener('click', () => {
    osk.enabled = !osk.enabled;
    updateOskButton();
    toast(osk.enabled ? 'Tastatura pe ecran este activă' : 'Tastatura pe ecran este oprită', 'info', 2000);
  });
  updateOskButton();
}

function updateOskButton() {
  $('#sb-osk')?.classList.toggle('ok', osk.enabled);
}

function updateSidebar(s) {
  const prof = s?.active_profile || 'senior';
  $('#sb-avatar').textContent = (PROFILE_LABELS[prof] || prof)[0];
  $('#sb-name').textContent = PROFILE_LABELS[prof] || prof;

  const unread = (s?.events || []).filter((e) => !e.acknowledged).length;
  const notesInfo = s?.home?.notes;
  setBadge('alerte', unread);
  setBadge('notite', notesInfo ? notesInfo.overdue || 0 : 0);

  const alarmBtn = $('#sb-alarm');
  const lvl = s?.alarm?.active ? s.alarm.level : 'ok';
  alarmBtn.className = lvl === 'critical' ? 'on' : lvl === 'warning' ? 'warn' : 'ok';

  const conn = $('#sb-conn');
  const node = s?.system?.node?.status;
  conn.className = !live.connected ? 'bad' : node === 'online' ? 'ok' : 'warn';
  conn.title = !live.connected ? 'Fără legătură cu hub-ul' : `Nod senzori: ${node}`;
}

function setBadge(id, n) {
  const b = sidebar.querySelector(`a[data-id="${id}"] .badge`);
  if (!b) return;
  b.textContent = n > 9 ? '9+' : String(n);
  b.classList.toggle('hidden', !n);
}

// ---------------------------------------------------------------- Router
function route() {
  const id = (location.hash.replace(/^#\/?/, '').split('?')[0]) || 'acasa';
  const page = PAGES[id] || dashboard;
  const pid = PAGES[id] ? id : 'acasa';
  if (pid === currentId) return;
  current?.destroy?.();
  osk.hide();
  $('#modal-root').innerHTML = '';
  pageEl.innerHTML = '';
  currentId = pid;
  sidebar.querySelectorAll('.nav a').forEach((a) => a.classList.toggle('active', a.dataset.id === pid));
  current = page.mount(pageEl, { navigate: (h) => { location.hash = h; } });
  if (live.state) current?.update?.(live.state);
}
window.addEventListener('hashchange', route);

// ------------------------------------------------ Banner alarmă & toasts
let lastEventId = null;
function handleState(s) {
  if (s?.home?.timezone) setTimezone(s.home.timezone);
  updateSidebar(s);

  const slot = $('#banner-slot');
  const a = s?.alarm;
  if (a?.active && !a.acknowledged) {
    const rules = (a.active_rules || []).map(ruleLabel).join(', ');
    slot.innerHTML = `<div class="alarm-banner">${icon('alert')}
      <div>Alarmă ${a.level === 'critical' ? 'CRITICĂ' : 'activă'}${rules ? ` · ${esc(rules)}` : ''}</div>
      <button class="btn sm" id="banner-ack">Confirmă</button></div>`;
    $('#banner-ack').onclick = () => guard(api.post('/api/acknowledge'), 'Alarmă confirmată');
  } else {
    slot.innerHTML = '';
  }

  const events = s?.events || [];
  const maxId = events.reduce((m, e) => Math.max(m, e.id), 0);
  if (lastEventId !== null && maxId > lastEventId) {
    events.filter((e) => e.id > lastEventId && !e.acknowledged).slice(0, 3).reverse()
      .forEach((e) => toast(e.message, e.severity === 'info' ? 'info' : e.severity));
  }
  lastEventId = maxId;

  let lost = $('#conn-lost');
  if (!live.connected) {
    if (!lost) {
      lost = document.createElement('div');
      lost.id = 'conn-lost';
      lost.className = 'conn-lost';
      lost.textContent = 'Reconectare la hub…';
      stage.appendChild(lost);
    }
  } else lost?.remove();

  if (s) current?.update?.(s);
}

// ---------------------------------------------------------------- Pornire
renderSidebar();
osk.init($('#osk'), stage);
homeSettings.load().catch(() => {});
live.subscribe(handleState);
live.connect();
if (!location.hash) location.hash = '#/acasa';
route();

// Ceasul și valorile relative se reîmprospătează chiar dacă nu vin mesaje noi.
setInterval(() => { if (live.state) current?.update?.(live.state); }, 30000);
