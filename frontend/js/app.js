// Punct de intrare: scalare scenă, bară laterală, router pe hash, banner alarmă, notificări live.
import { api, live } from './api.js';
import { can, canMeds, currentAccess, initActivityPing, isDevice, LEVEL_NAMES, lockNow, MEDS_LOCKED_MSG, openUnlock } from './access.js';
import { icon } from './icons.js';
import { osk } from './keyboard.js';
import { display, homeSettings } from './settings-store.js';
import { $, confirmModal, esc, guard, openModal, ruleLabel, setTimezone, toast } from './ui.js';

import dashboard from './pages/dashboard.js';
import floorplan from './pages/floorplan.js';
import climate from './pages/climate.js';
import weather from './pages/weather.js';
import alerts from './pages/alerts.js';
import notes from './pages/notes.js';
import settings from './pages/settings.js';
import cards from './pages/cards.js';
import senior from './pages/senior.js';
import camera from './pages/camera.js';

const PAGES = { acasa: dashboard, casa: floorplan, climat: climate, vreme: weather, alerte: alerts, notite: notes, setari: settings, cartele: cards, medicamente: senior, camera };
// [id, pictogramă, etichetă, nivel minim, doar pe telefon]
const NAV = [
  ['acasa', 'home', 'Acasă', 'guest'],
  ['casa', 'floorplan', 'Planul casei', 'guest'],
  ['camera', 'camera', 'Cameră', 'camera', true],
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

// Telefon: panoul deschis din rețea (kiosk-ul folosește http://localhost) sau ecranul e îngust.
const REMOTE = !['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
const MOBILE = REMOTE || window.innerWidth <= 700;
document.body.classList.toggle('mobile', MOBILE);

const stage = $('#stage');
const pageEl = $('#page');
const sidebar = $('#sidebar');
let current = null;
let currentId = null;

display.apply();

// ------------------------------------------------------------ Scalare 5:3
function fit() {
  if (MOBILE) { stage.style.transform = 'none'; return; }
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
    <nav class="nav">${NAV.filter((n) => MOBILE || !n[4]).map(([id, ic, label]) => `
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
  if (MOBILE) renderMobileTop();
}

// ------------------------------------------------- Bara de sus pe telefon
function renderMobileTop() {
  const top = document.createElement('header');
  top.className = 'mtop';
  top.innerHTML = `
    <div class="mtop-title"><b>EdgeGuard</b><span id="mt-room" class="tiny muted"></span></div>
    <button class="mtop-btn" id="mt-alarm" aria-label="Alarmă">${icon('shield')}</button>
    <button class="mtop-btn sos" id="mt-sos" aria-label="SOS — cere ajutor">SOS</button>
    <button class="avatar" id="mt-avatar" aria-label="Contul meu"></button>`;
  stage.prepend(top);
  $('#mt-alarm').onclick = () => $('#sb-alarm').click();
  $('#mt-avatar').onclick = openSessionMenu;
  $('#mt-sos').onclick = sendSos;
}

async function sendSos() {
  if (await confirmModal('Trimit SOS?', 'Pe panoul din casă pornește o alarmă critică și se anunță că ai cerut ajutor.', 'Trimite SOS', true)) {
    await guard(api.post('/api/sos'), 'SOS trimis — panoul a pornit alarma');
  }
}

async function setDeviceMode(mode) {
  try {
    await api.put('/api/device/self', { mode });
    if (mode === 'accessible') location.href = '/app/m/accessible.html';
  } catch (e) { toast(e.message, 'error'); }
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
  if (isDevice()) { openDeviceMenu(acc); return; }
  if (!acc.session && !acc.setup_mode) { openUnlock('user', 'Deblochează panoul pentru acces la toate funcțiile tale.'); return; }
  const mins = acc.expires_in_sec != null ? Math.ceil(acc.expires_in_sec / 60) : null;
  openModal(`
    <h3>${esc(acc.session?.label || LEVEL_NAMES[acc.level])}</h3>
    <div class="small muted" style="line-height:1.5">${acc.setup_mode
      ? 'Mod configurare: nu există încă nicio cartelă de administrator, deci panoul este deschis complet. Înrolează o cartelă în Setări → Cartele RFID.'
      : `Nivel: <b style="color:var(--text)">${esc(LEVEL_NAMES[acc.level])}</b>${mins != null ? ` · se blochează automat în ${mins} min fără activitate` : ''}.`}</div>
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

/** Meniul telefonului: cine e conectat, intrare cu PIN, mod accesibil, ieșire. */
function openDeviceMenu(acc) {
  const mins = acc.expires_in_sec != null ? Math.ceil(acc.expires_in_sec / 60) : null;
  openModal(`
    <h3>${icon('phone', 'style="width:18px;height:18px;vertical-align:-3px"')} ${esc(acc.device?.name || 'Telefon')}</h3>
    <div class="small muted" style="line-height:1.5">${acc.session
      ? `Conectat ca <b style="color:#fff">${esc(acc.session.label)}</b> · ${esc(LEVEL_NAMES[acc.level])}${mins != null ? ` · ieșire automată în ${mins} min fără activitate` : ''}.`
      : 'Neconectat: vezi doar ecranul principal. Intră cu PIN-ul tău pentru cameră, climat, notițe și celelalte.'}</div>
    <div class="col" style="gap:8px">
      ${acc.session ? '' : `<button class="btn primary big" data-a="pin">${icon('unlock')}Intră cu PIN-ul</button>`}
      <button class="btn big" data-a="voice">${icon('speaker')}Mod accesibil (pentru nevăzători)</button>
      ${acc.session ? `<button class="btn accent big" data-a="lock">${icon('lock')}Ieși din cont</button>` : ''}
    </div>
    <div class="tiny muted">Pe acest telefon intri doar tu; panoul din casă rămâne cum era.</div>
    <div class="foot"><button class="btn ghost" data-a="close">Închide</button></div>`, (m, close) => {
    m.addEventListener('click', (e) => {
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (!a) return;
      close();
      if (a === 'pin') openUnlock('user', 'Introdu PIN-ul tău personal (sau codul de admin).');
      if (a === 'lock') lockNow();
      if (a === 'voice') setDeviceMode('accessible');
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
    const ok = can(PAGE_LEVEL[a.dataset.id]);
    a.querySelector('.nav-lock').classList.toggle('hidden', ok);
    // Pe telefon ascundem paginile la care nu ai acces (bara de jos are loc puțin).
    a.classList.toggle('denied', !ok);
  });
  if (MOBILE) {
    const mAvatar = $('#mt-avatar');
    mAvatar.className = avatar.className;
    mAvatar.innerHTML = avatar.innerHTML;
    $('#mt-room').textContent = acc.session ? `· ${acc.session.label}` : '· neconectat';
    $('#mt-alarm').className = `mtop-btn ${s?.alarm?.active ? (s.alarm.level === 'critical' ? 'on' : 'warn') : 'ok'}`;
  }

  const unread = (s?.events || []).filter((e) => !e.acknowledged).length;
  const notesInfo = s?.home?.notes;
  setBadge('alerte', unread);
  sidebar.querySelector('a[data-id="alerte"] .badge')?.classList.toggle('crit', (s?.events || []).some((e) => !e.acknowledged && e.severity === 'critical'));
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
let lastSessionKey = null;
function handleState(s) {
  if (s?.home?.timezone) setTimezone(s.home.timezone);
  display.updateSun(s);
  updateSidebar(s);

  // Vârstnicul care intră cu PIN-ul lui ajunge direct la medicamentele lui.
  const sess = s?.access?.session;
  const sessionKey = sess ? `${sess.via}:${sess.person_id ?? sess.uid ?? sess.label}` : null;
  // Telefonul în mod accesibil folosește pagina cu butoane mari și voce.
  if (s?.access?.device?.mode === 'accessible') { location.replace('/app/m/accessible.html'); return; }
  if (sessionKey !== lastSessionKey) {
    lastSessionKey = sessionKey;
    if (s?.access?.meds_access === 'senior' && currentId !== 'medicamente') location.hash = '#/medicamente';
  }

  const slot = $('#banner-slot');
  const a = s?.alarm;
  // Doar alarmele critice (gaz, SOS) mai apar ca bandă sus; restul se văd doar la clopoțelul Alerte.
  if (a?.active && !a.acknowledged && a.level === 'critical') {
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
  // (doar cu o stare reală; la deschiderea conexiunii starea e încă goală)
  if (s && currentId && !can(PAGE_LEVEL[currentId])) {
    location.hash = '#/acasa';
    toast('Panoul este în modul dashboard — pagina necesită o cartelă', 'info');
  }

  // Pe panoul din casă: semn vizibil când cineva privește camera de pe telefon.
  if (!isDevice()) {
    const viewers = s?.camera_viewers || [];
    let pill = $('#cam-viewers');
    if (viewers.length) {
      if (!pill) {
        pill = document.createElement('div');
        pill.id = 'cam-viewers';
        pill.className = 'cam-viewers';
        stage.appendChild(pill);
      }
      pill.innerHTML = `${icon('eye')}<span>Camera e privită de pe: ${esc(viewers.join(', '))}</span>`;
    } else pill?.remove();
  }

  // Alertele noi nu mai apar ca mesaje pop-up: se numără doar pe clopoțelul din meniu.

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
// Un telefon neasociat ajunge la pagina de asociere.
if (REMOTE) {
  fetch('/api/device/self', { cache: 'no-store' }).then((r) => {
    if (r.status === 401) location.replace('/app/m/');
  }).catch(() => {});
}
if (MOBILE) osk.enabled = false;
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
