// Punct de intrare: scalare scenă, bară laterală, router pe hash, banner alarmă, notificări live.
import { api, live } from './api.js';
import { can, canMeds, currentAccess, initActivityPing, LEVEL_NAMES, lockNow, MEDS_LOCKED_MSG, openUnlock } from './access.js';
import { icon } from './icons.js';
import { osk } from './keyboard.js';
import { homeSettings } from './settings-store.js';
import { $, esc, guard, openModal, ruleLabel, setTimezone, toast } from './ui.js';

import dashboard from './pages/dashboard.js';
import climate from './pages/climate.js';
import weather from './pages/weather.js';
import alerts from './pages/alerts.js';
import notes from './pages/notes.js';
import settings from './pages/settings.js';
import cards from './pages/cards.js';
import senior from './pages/senior.js';

const PAGES = { acasa: dashboard, climat: climate, vreme: weather, alerte: alerts, notite: notes, setari: settings, cartele: cards, medicamente: senior };
// [id, pictogramă, etichetă, nivel minim]
const NAV = [
  ['acasa', 'home', 'Acasă', 'guest'],
  ['medicamente', 'pill', 'Medicamente', 'meds'],
  ['climat', 'thermo', 'Climat', 'user'],
  ['vreme', 'cloud', 'Vreme', 'user'],
  ['alerte', 'bell', 'Alerte', 'guest'],
  ['notite', 'notes', 'Notițe', 'user'],
  ['setari', 'settings', 'Setări', 'admin'],
];
const PAGE_LEVEL = { ...Object.fromEntries(NAV.map(([id, , , lvl]) => [id, lvl])), cartele: 'admin' };
// Sub-pagini evidențiate în bara laterală sub pagina părinte
const NAV_PARENT = { cartele: 'setari' };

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
    <button class="avatar" id="sb-avatar"></button>
    <div class="avatar-name" id="sb-name"></div>
    <nav class="nav">${NAV.map(([id, ic, label]) => `
      <a href="#/${id}" data-id="${id}" title="${label}" aria-label="${label}">${icon(ic)}<span class="badge hidden"></span><span class="nav-lock hidden">${icon('lock')}</span></a>`).join('')}
    </nav>
    <div class="nav-spacer"></div>
    <div class="side-pill">
      <button id="sb-alarm" title="Confirmă alarma">${icon('shield')}</button>
      <button id="sb-conn" title="Conexiune hub">${icon('wifi')}</button>
      <button id="sb-osk" title="Tastatură pe ecran">${icon('keyboard')}</button>
    </div>`;
  $('#sb-alarm').addEventListener('click', async () => {
    const a = live.state?.alarm;
    if (a?.active && can('user')) await guard(api.post('/api/acknowledge'), 'Alarmă confirmată');
    else location.hash = '#/alerte';
  });
  $('#sb-avatar').addEventListener('click', openSessionMenu);
  // Paginile blocate deschid fereastra de deblocare în loc să navigheze.
  sidebar.querySelector('.nav').addEventListener('click', (e) => {
    const a = e.target.closest('a[data-id]');
    if (a && !can(PAGE_LEVEL[a.dataset.id])) {
      e.preventDefault();
      denyPage(a.dataset.id, a.title);
    }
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

/** Fereastra de deblocare potrivită paginii refuzate. */
function denyPage(id, title = id) {
  const lvl = PAGE_LEVEL[id];
  if (lvl === 'meds') openUnlock('user', MEDS_LOCKED_MSG);
  else openUnlock(lvl, `Pagina „${title}” necesită o cartelă de ${LEVEL_NAMES[lvl].toLowerCase()}.`);
}

function openSessionMenu() {
  const acc = currentAccess();
  if (!acc.session && !acc.setup_mode) { openUnlock('user', 'Deblochează panoul pentru acces la toate funcțiile tale.'); return; }
  const mins = acc.expires_in_sec != null ? Math.ceil(acc.expires_in_sec / 60) : null;
  openModal(`
    <h3>${esc(acc.session?.label || LEVEL_NAMES[acc.level])}</h3>
    <div class="small muted" style="line-height:1.5">${acc.setup_mode
      ? 'Mod configurare: nu există încă nicio cartelă de administrator, deci panoul este deschis complet. Înrolează o cartelă în Setări → Cartele RFID.'
      : `Nivel: <b style="color:#fff">${esc(LEVEL_NAMES[acc.level])}</b>${mins != null ? ` · se blochează automat în ${mins} min fără activitate` : ''}.`}</div>
    <div class="foot">
      <button class="btn ghost" data-a="close">Închide</button>
      ${acc.setup_mode ? '<button class="btn primary" data-a="cards">Cartele RFID</button>' : `<button class="btn accent" data-a="lock">${icon('lock')}Blochează acum</button>`}
    </div>`, (m, close) => {
    m.addEventListener('click', (e) => {
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (!a) return;
      close();
      if (a === 'lock') lockNow();
      if (a === 'cards') location.hash = '#/setari';
    });
  });
}

function updateSidebar(s) {
  const acc = s?.access || currentAccess();
  const avatar = $('#sb-avatar');
  const label = acc.session?.label || (acc.setup_mode ? 'Configurare' : (acc.level === 'guest' ? 'Dashboard' : LEVEL_NAMES[acc.level]));
  avatar.className = `avatar lvl-${acc.level} ${acc.setup_mode ? 'setup' : ''}`;
  avatar.innerHTML = acc.session ? esc(label.trim()[0]?.toUpperCase() || '?') : icon(acc.setup_mode ? 'settings' : 'lock');
  $('#sb-name').textContent = label.length > 11 ? `${label.slice(0, 10)}…` : label;
  sidebar.querySelectorAll('.nav a').forEach((a) => {
    a.querySelector('.nav-lock').classList.toggle('hidden', can(PAGE_LEVEL[a.dataset.id]));
  });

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
  let id = (location.hash.replace(/^#\/?/, '').split('?')[0]) || 'acasa';
  if (live.state && PAGES[id] && !can(PAGE_LEVEL[id])) {
    // Fără nivelul necesar: rămânem pe pagina principală și cerem cartela.
    if (live.state) denyPage(id);
    id = 'acasa';
    history.replaceState(null, '', '#/acasa');
  }
  const page = PAGES[id] || dashboard;
  const pid = PAGES[id] ? id : 'acasa';
  if (pid === currentId) return;
  current?.destroy?.();
  osk.hide();
  $('#modal-root').innerHTML = '';
  pageEl.innerHTML = '';
  currentId = pid;
  sidebar.querySelectorAll('.nav a').forEach((a) => a.classList.toggle('active', a.dataset.id === (NAV_PARENT[pid] || pid)));
  current = page.mount(pageEl, { navigate: (h) => { location.hash = h; } });
  if (live.state) current?.update?.(live.state);
}
window.addEventListener('hashchange', route);

// ------------------------------------------------ Banner alarmă & toasts
let lastEventId = null;
let lastSessionKey = null;
function handleState(s) {
  if (s?.home?.timezone) setTimezone(s.home.timezone);
  updateSidebar(s);

  // Vârstnicul care intră cu PIN-ul lui ajunge direct la medicamentele lui.
  const sess = s?.access?.session;
  const sessionKey = sess ? `${sess.via}:${sess.person_id ?? sess.uid ?? sess.label}` : null;
  if (sessionKey !== lastSessionKey) {
    lastSessionKey = sessionKey;
    if (s?.access?.meds_access === 'senior' && currentId !== 'medicamente') location.hash = '#/medicamente';
  }

  const slot = $('#banner-slot');
  const a = s?.alarm;
  if (a?.active && !a.acknowledged) {
    const rules = (a.active_rules || []).map(ruleLabel).join(', ');
    slot.innerHTML = `<div class="alarm-banner">${icon('alert')}
      <div>Alarmă ${a.level === 'critical' ? 'CRITICĂ' : 'activă'}${rules ? ` · ${esc(rules)}` : ''}</div>
      <button class="btn sm" id="banner-ack">${can('user') ? 'Confirmă' : 'Vezi'}</button></div>`;
    $('#banner-ack').onclick = () => {
      if (can('user')) guard(api.post('/api/acknowledge'), 'Alarmă confirmată');
      else location.hash = '#/alerte';
    };
  } else if (s?.home?.meds_alert?.due_now && currentId !== 'medicamente') {
    // Memento pe ecranul comun, fără numele medicamentelor.
    const ma = s.home.meds_alert;
    slot.innerHTML = `<button class="setup-banner meds-banner" id="meds-banner">${icon('pill')}E ora medicamentelor${ma.persons?.length ? ` pentru ${esc(ma.persons.join(', '))}` : ''} · ${canMeds() ? 'deschide' : 'intră cu PIN-ul'}</button>`;
    $('#meds-banner').onclick = () => {
      if (canMeds()) location.hash = '#/medicamente';
      else openUnlock('user', MEDS_LOCKED_MSG);
    };
  } else if (s?.access?.setup_mode) {
    slot.innerHTML = `<button class="setup-banner" id="setup-banner">${icon('fingerprint')}Mod configurare: înrolează o cartelă de administrator pentru a activa blocarea</button>`;
    $('#setup-banner').onclick = () => { location.hash = '#/setari'; };
  } else {
    slot.innerHTML = '';
  }

  // Dacă sesiunea a expirat pe o pagină restricționată, revenim pe pagina principală.
  if (currentId && !can(PAGE_LEVEL[currentId])) {
    location.hash = '#/acasa';
    toast('Panoul este în modul dashboard — pagina necesită o cartelă', 'info');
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
initActivityPing(stage);
osk.init($('#osk'), stage);
homeSettings.load().catch(() => {});
live.subscribe(handleState);
live.connect();
if (!location.hash) location.hash = '#/acasa';
route();

// Ceasul și valorile relative se reîmprospătează chiar dacă nu vin mesaje noi.
setInterval(() => { if (live.state) current?.update?.(live.state); }, 30000);
