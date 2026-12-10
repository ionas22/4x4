// Mod accesibil pentru persoane nevăzătoare: butoane mari, răspunsuri citite cu voce de telefon
// (speechSynthesis) și vibrații. Nu folosește microfonul.
import { api, live } from '../js/api.js';
import { decodePhoto, takePhoto } from '../js/barcode.js';
import { icon } from '../js/icons.js';

const $ = (id) => document.getElementById(id);
document.querySelectorAll('[data-icon]').forEach((el) => { el.innerHTML = icon(el.dataset.icon); });
const sayEl = $('say');

// ------------------------------------------------------------------ vorbire
// „app": aplicația citește cu voce; „reader": textul e anunțat de TalkBack/VoiceOver (fără dublură).
let voiceMode = localStorage.getItem('eg_voice') || 'app';
let lastSaid = '';
let roVoice = null;

function pickVoice() {
  roVoice = speechSynthesis.getVoices().find((v) => v.lang?.toLowerCase().startsWith('ro')) || null;
}
if ('speechSynthesis' in window) {
  pickVoice();
  speechSynthesis.onvoiceschanged = pickVoice;
}

function say(text, { interrupt = true } = {}) {
  lastSaid = text;
  sayEl.textContent = text;
  if (voiceMode !== 'app' || !('speechSynthesis' in window)) return Promise.resolve();
  if (interrupt) speechSynthesis.cancel();
  return new Promise((resolve) => {
    const u = new SpeechSynthesisUtterance(text);
    u.lang = 'ro-RO';
    if (roVoice) u.voice = roVoice;
    u.rate = 0.95;
    u.onend = resolve;
    u.onerror = resolve;
    speechSynthesis.speak(u);
  });
}

function applyVoiceMode() {
  sayEl.setAttribute('aria-live', voiceMode === 'reader' ? 'assertive' : 'off');
  $('voice-mode').setAttribute('aria-pressed', String(voiceMode === 'reader'));
  $('voice-mode-label').textContent = voiceMode === 'reader' ? 'Citește TalkBack' : 'Citește aplicația';
}

// ---------------------------------------------------------------- vibrații
const VIBE = {
  tap: 30,
  ok: [60, 60, 60],
  error: [200, 100, 200],
  info: 80,
  warning: [300, 150, 300, 150, 300],
  critical: [900, 200, 900, 200, 900],
  gas: [2000, 300, 2000, 300, 2000],
  sos: [100, 80, 100, 80, 100, 250, 400, 120, 400, 120, 400, 250, 100, 80, 100, 80, 100],
  meds: [150, 120, 150, 120, 600],
};
const vibrate = (p) => { try { navigator.vibrate?.(VIBE[p] ?? p); } catch { /* fără vibrații */ } };

// ------------------------------------------------------------ stare & util
const state = () => live.state;
const access = () => state()?.access || { level: 'guest' };
const fmt = (v, d = 0) => (typeof v === 'number' && Number.isFinite(v) ? v.toFixed(d).replace('.', ',') : null);
const tz = () => state()?.home?.timezone || 'Europe/Bucharest';
const timeText = () => new Intl.DateTimeFormat('ro-RO', { hour: 'numeric', minute: '2-digit', timeZone: tz() }).format(new Date());
const dateText = () => new Intl.DateTimeFormat('ro-RO', { weekday: 'long', day: 'numeric', month: 'long', timeZone: tz() }).format(new Date());

async function call(fn, deniedText) {
  try {
    return await fn();
  } catch (e) {
    vibrate('error');
    if (e.status === 403) await say(deniedText || `${e.message} Apasă „Intră cu PIN-ul”.`);
    else await say(`Nu a mers: ${e.message}`);
    return null;
  }
}

// -------------------------------------------------------------- acțiuni
const actions = {
  async repeat() { await say(lastSaid || 'Încă nu am spus nimic.'); },
  async time() { await say(`Este ora ${timeText()}, ${dateText()}.`); },

  async indoor() {
    const s = state()?.sensors || {};
    const th = state()?.home?.thermostat;
    const parts = [];
    if (fmt(s.temp_c, 1)) parts.push(`În casă sunt ${fmt(s.temp_c, 1)} grade`);
    if (fmt(s.hum_pct)) parts.push(`umiditatea este ${fmt(s.hum_pct)} la sută`);
    if (th && th.mode !== 'off' && fmt(th.target_c, 1)) parts.push(`termostatul e reglat la ${fmt(th.target_c, 1)} grade`);
    await say(parts.length ? `${parts.join(', ')}.` : 'Nu am încă citiri de la senzorul din casă.');
  },

  async weather() {
    const w = state()?.home?.weather;
    if (!w?.current) { await say('Nu am prognoza meteo acum.'); return; }
    const c = w.current;
    const place = typeof w.location === 'string' ? w.location : w.location?.name;
    await say(`Afară${place ? ` în ${place}` : ''}: ${c.desc || ''}, ${fmt(c.temp_c)} grade, se simt ca ${fmt(c.feels_c)}. Vânt ${fmt(c.wind_kmh)} kilometri pe oră.`);
  },
  async weather_tomorrow() {
    const d = state()?.home?.weather?.daily?.[1];
    if (!d) { await say('Nu am prognoza pentru mâine.'); return; }
    const rain = typeof d.precip_prob === 'number' && d.precip_prob >= 40 ? ` Șanse de precipitații ${d.precip_prob} la sută, ia umbrela.` : '';
    await say(`Mâine: ${d.desc || ''}, între ${fmt(d.min_c)} și ${fmt(d.max_c)} grade.${rain}`);
  },

  async lights_toggle() {
    const on = !state()?.relay?.active;
    const r = await call(() => api.post('/api/home/lights', { on }));
    if (r) { vibrate('ok'); await say(on ? 'Am aprins lumina.' : 'Am stins lumina.'); }
  },

  async warmer() { await stepThermostat(1); },
  async cooler() { await stepThermostat(-1); },

  async alarms() {
    const s = state();
    const a = s?.alarm;
    const unread = (s?.events || []).filter((e) => !e.acknowledged && e.severity !== 'info').slice(0, 3);
    let text = a?.active ? `Atenție! Alarmă ${a.level === 'critical' ? 'critică' : 'activă'}. ` : 'Nu este nicio alarmă activă. ';
    if (unread.length) text += `Ultimele alerte: ${unread.map((e) => e.message).join('. ')}.`;
    await say(text);
  },
  async alarm_ack() {
    if (!state()?.alarm?.active) { await say('Nu este nicio alarmă de oprit.'); return; }
    const r = await call(() => api.post('/api/acknowledge'));
    if (r) { vibrate('ok'); await say('Am confirmat și oprit alarma.'); }
  },

  async presence() {
    const s = state();
    const v = s?.sensors?.vision || {};
    const recent = (s?.events || []).find((e) => /careledger_rfid|panel_login/.test(e.rule || ''));
    let text = v.person_present ? 'Camera vede o persoană acum.' : v.motion_in_roi || s?.sensors?.pir ? 'Este mișcare în cameră.' : 'Nu se vede nicio mișcare acum.';
    if (recent) text += ` Ultima intrare: ${recent.message}`;
    await say(text);
  },

  async notes_read() {
    const data = await call(() => api.get('/api/notes'));
    if (!data) return;
    const todos = (data.notes || []).filter((n) => n.kind === 'todo' && !n.done).slice(0, 8);
    await say(todos.length ? `Ai ${todos.length} lucruri de făcut: ${todos.map((n) => n.title).join('. ')}.` : 'Nu ai nimic de făcut în listă.');
  },

  async meds_list() {
    const data = await call(() => api.get('/api/meds'), 'Medicamentele sunt doar pentru persoana vârstnică. Apasă „Intră cu PIN-ul” și introdu PIN-ul ei.');
    if (!data) return;
    const items = data.today?.items || [];
    if (!items.length) { await say('Nu ai medicamente programate azi.'); return; }
    const label = { taken: 'luat', missed: 'ratat', pending: 'de luat acum', upcoming: 'urmează', skipped: 'sărit' };
    const lines = items.map((i) => `La ${i.time}: ${i.name}${i.dose ? `, ${i.dose}` : ''} — ${i.can_confirm && i.status !== 'taken' ? 'de luat acum' : label[i.status] || i.status}`);
    await say(`Azi ai ${items.length === 1 ? 'o doză' : `${items.length} doze`}, ai luat ${data.today.taken}.\n${lines.join('.\n')}.`);
  },
  async meds_taken() {
    const r = await call(() => api.post('/api/meds/confirm-now'), 'Doar persoana vârstnică poate confirma. Apasă „Intră cu PIN-ul”.');
    if (!r) return;
    if (r.confirmed) { vibrate('ok'); await say(`Am notat: ${r.confirmed === 1 ? 'o doză luată' : `${r.confirmed} doze luate`}. Mulțumesc!`); }
    else await say('Acum nu ai nicio doză de luat. Apasă „Medicamentele de azi” pentru program.');
  },
  meds_scan, // separat: camera trebuie deschisă direct din atingere

  async pin() {
    if (access().session) {
      await call(() => api.post('/api/access/logout'));
      await say('Am ieșit din cont.');
    } else openPin();
  },
  async voice_mode() {
    voiceMode = voiceMode === 'app' ? 'reader' : 'app';
    localStorage.setItem('eg_voice', voiceMode);
    applyVoiceMode();
    await say(voiceMode === 'app' ? 'Aplicația va citi cu voce.' : 'Textul va fi citit de TalkBack sau VoiceOver.');
  },
  async normal_mode() {
    await call(() => api.put('/api/device/self', { mode: 'normal' }));
    location.href = '/app/#/acasa';
  },

  async summary() {
    const s = state();
    const parts = [`Bună${access().session ? `, ${access().session.label}` : ''}. Este ${dateText()}, ora ${timeText()}.`];
    if (fmt(s?.sensors?.temp_c, 1)) parts.push(`În casă sunt ${fmt(s.sensors.temp_c, 1)} grade.`);
    const c = s?.home?.weather?.current;
    if (c) parts.push(`Afară ${c.desc || ''}, ${fmt(c.temp_c)} grade.`);
    if (s?.alarm?.active) parts.push('Atenție, este o alarmă activă.');
    const unread = (s?.events || []).filter((e) => !e.acknowledged && e.severity !== 'info').length;
    if (unread) parts.push(`Ai ${unread} alerte neconfirmate.`);
    const ma = s?.home?.meds_alert;
    if (ma?.due_now) parts.push(`E ora medicamentelor${ma.persons?.length ? ` pentru ${ma.persons.join(', ')}` : ''}.`);
    const med = s?.home?.meds;
    if (med?.today?.total) parts.push(`Azi ai luat ${med.today.taken} din ${med.today.total} doze.`);
    const todo = s?.home?.notes?.open_todos;
    if (todo) parts.push(`Ai ${todo} lucruri de făcut.`);
    await say(parts.join(' '));
  },
};

async function stepThermostat(delta) {
  const cur = state()?.home?.thermostat?.target_c ?? 21;
  const target = Math.min(35, Math.max(5, Math.round(cur + delta)));
  const r = await call(() => api.put('/api/home/thermostat', { target_c: target, mode: 'auto' }));
  if (r) { vibrate('ok'); await say(`Am reglat termostatul la ${target} grade.`); }
}

document.querySelectorAll('[data-act]').forEach((b) => {
  b.addEventListener('click', async () => {
    const act = actions[b.dataset.act];
    if (!act || b.classList.contains('busy')) return;
    vibrate('tap');
    b.classList.add('busy');
    try { await act(); } finally { b.classList.remove('busy'); }
  });
});

// ------------------------------------------- „Ce medicament țin în mână?"
async function meds_scan() {
  // Camera se deschide imediat (browserul o permite doar direct dintr-o atingere).
  const photoPromise = takePhoto();
  say('Se deschide camera. Ține cutia la o palmă de telefon, cu codul de bare spre cameră, și fă poza.');
  const photo = await photoPromise;
  if (!photo) { await say('Am renunțat la poză.'); return; }
  await say('Citesc codul de bare…');
  const m = await call(() => decodePhoto(photo), 'Recunoașterea cutiei e pentru persoana vârstnică. Apasă „Intră cu PIN-ul”.');
  if (!m) return;
  if (!m.code) { vibrate('error'); await say('Nu am găsit niciun cod de bare în poză. Încearcă din nou, cu mai multă lumină și codul mai aproape.'); return; }
  vibrate('ok');
  if (m.found) {
    const med = m.medication;
    let text = `Este ${med.name}${med.dose ? `, ${med.dose}` : ''}.`;
    if (m.due_now) text += ' Este exact cel de luat acum. După ce îl iei, apasă „Am luat pastila”.';
    else if (m.next_time) text += ` Atenție, nu e ora lui acum. Următoarea doză este la ${m.next_time}.`;
    else if (m.taken_today?.length) text += ` L-ai luat deja azi la ${m.taken_today.join(' și ')}.`;
    else text += ' Nu mai ai doze din el azi.';
    await say(text);
    return;
  }
  await assignBarcode(m.code);
}

/** Cod necunoscut: îl legăm de un medicament din listă, ca să fie recunoscut data viitoare. */
async function assignBarcode(code) {
  const data = await call(() => api.get('/api/meds'));
  const meds = data?.medications || [];
  if (!meds.length) { await say('Nu recunosc această cutie și nu ai medicamente în listă.'); return; }
  const dlg = $('assign-dlg');
  const list = $('assign-list');
  list.innerHTML = meds.map((x) => `<button class="btn" data-id="${x.id}">Este ${escapeHtml(x.name)}</button>`).join('')
    + '<button class="btn" data-id="">Nu e niciunul</button>';
  dlg.showModal();
  say('Nu recunosc această cutie. Dacă știi ce este, alege numele medicamentului din listă și o voi recunoaște data viitoare.');
  list.onclick = async (e) => {
    const b = e.target.closest('[data-id]');
    if (!b) return;
    dlg.close();
    const med = meds.find((x) => String(x.id) === b.dataset.id);
    if (!med) { await say('Bine, nu am salvat nimic.'); return; }
    const r = await call(() => api.put(`/api/meds/manage/${med.id}`, { name: med.name, dose: med.dose, notes: med.notes, times: med.times, barcode: code }));
    if (r) { vibrate('ok'); await say(`Gata. Data viitoare voi recunoaște ${med.name}.`); }
  };
}

function escapeHtml(s) { return String(s ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`); }

// -------------------------------------------------------------------- SOS
let sosTimer = null;
let sosHold = null;
const sosBtn = $('sos');

function armSos() {
  if (sosTimer) return;
  vibrate('sos');
  sosBtn.classList.add('armed');
  sosBtn.textContent = 'ANULEAZĂ SOS';
  let left = 5;
  say(`Trimit SOS în ${left} secunde. Apasă butonul roșu ca să anulezi.`);
  sosTimer = setInterval(async () => {
    left -= 1;
    if (left > 0) { vibrate('tap'); return; }
    stopSos();
    const r = await call(() => api.post('/api/sos'));
    if (r) { vibrate('sos'); await say('SOS trimis. Panoul din casă a pornit alarma și anunță că ai nevoie de ajutor.'); }
  }, 1000);
}
function stopSos() {
  clearInterval(sosTimer);
  sosTimer = null;
  sosBtn.classList.remove('armed');
  sosBtn.textContent = 'SOS';
}

sosBtn.addEventListener('pointerdown', () => {
  if (sosTimer) { stopSos(); vibrate('ok'); say('SOS anulat.'); return; }
  sosBtn.classList.add('holding');
  vibrate('tap');
  sosHold = setTimeout(() => { sosBtn.classList.remove('holding'); armSos(); }, 2000);
});
['pointerup', 'pointerleave', 'pointercancel'].forEach((ev) => sosBtn.addEventListener(ev, () => {
  clearTimeout(sosHold);
  sosBtn.classList.remove('holding');
}));
// TalkBack/VoiceOver trimit „click" la dublă atingere (fără apăsare lungă): pornim numărătoarea de 5 s.
sosBtn.addEventListener('click', (e) => { if (e.detail === 0 && !sosTimer) armSos(); });

// -------------------------------------------------------------------- PIN
const pinDlg = $('pin-dlg');
let pin = '';
function openPin() {
  pin = '';
  $('pin-dots').textContent = '0 cifre';
  pinDlg.showModal();
  say('Introdu PIN-ul pe tastatură, apoi apasă OK. Tastele sunt pe trei coloane, ca la telefon.');
}
pinDlg.addEventListener('click', async (e) => {
  const k = e.target.closest('[data-k]')?.dataset.k;
  if (!k) return;
  vibrate('tap');
  if (k === 'close') { pinDlg.close(); return; }
  if (k === 'del') pin = pin.slice(0, -1);
  else if (k === 'ok') {
    const code = pin;
    pin = '';
    try {
      const r = await api.post('/api/access/pin', { pin: code });
      pinDlg.close();
      vibrate('ok');
      await say(`Bun venit${r?.session?.label ? `, ${r.session.label}` : ''}.`);
    } catch (err) {
      vibrate('error');
      await say(err.message || 'PIN greșit.');
    }
  } else if (pin.length < 8) pin += k;
  // Nu rostim cifrele (s-ar auzi în cameră); doar câte au fost introduse.
  const n = pin.length;
  $('pin-dots').textContent = `${n} ${n === 1 ? 'cifră' : 'cifre'}`;
});

// ------------------------------------------------- anunțuri live (WebSocket)
let lastEventId = null;
let lastMedsDue = null;
let lastSessionKey;

function onState(s) {
  $('conn').classList.toggle('ok', live.connected);
  $('conn').setAttribute('aria-label', live.connected ? 'Conectat la panou' : 'Fără legătură cu panoul');
  if (!s) return;
  const acc = s.access || {};
  if (acc.device && acc.device.mode !== 'accessible') { location.replace('/app/#/acasa'); return; }
  $('who').textContent = acc.session ? `Conectat: ${acc.session.label}` : 'Neconectat · apasă „Intră cu PIN-ul”';
  $('pin-label').textContent = acc.session ? 'Ieși din cont' : 'Intră cu PIN-ul';
  const lightsOn = !!s.relay?.active;
  $('lights-label').textContent = lightsOn ? 'Lumina e aprinsă · stinge' : 'Lumina e stinsă · aprinde';
  $('lights-btn').classList.toggle('on', lightsOn);

  const key = acc.session ? `${acc.session.via}:${acc.session.label}` : '';
  if (lastSessionKey !== undefined && key !== lastSessionKey && !key) say('Ai fost deconectat după o perioadă fără activitate.', { interrupt: false });
  lastSessionKey = key;

  // Alerte noi: citite cu voce + vibrație după gravitate.
  const events = s.events || [];
  const maxId = events.reduce((m, e) => Math.max(m, e.id), 0);
  if (lastEventId !== null && maxId > lastEventId) {
    for (const e of events.filter((x) => x.id > lastEventId).reverse()) {
      // Informațiile mărunte nu se citesc; intrările cu cartela, mementourile și SOS-ul da.
      if (e.severity === 'info' && !/^(sos|careledger_rfid|medication_due|medication_taken|reminder)$/.test(e.rule || '')) continue;
      const pattern = e.rule === 'sos' ? 'sos' : /gas/.test(e.rule || '') ? 'gas' : /medication/.test(e.rule || '') ? 'meds' : e.severity === 'critical' ? 'critical' : e.severity === 'warning' ? 'warning' : 'info';
      vibrate(pattern);
      say(`${e.severity === 'critical' ? 'Atenție! ' : ''}${e.message}`, { interrupt: e.severity === 'critical' });
    }
  }
  lastEventId = maxId;

  // Memento pentru medicamente (generic pe ecranul comun; cu detalii după PIN).
  const due = !!s.home?.meds_alert?.due_now;
  if (lastMedsDue === false && due) {
    vibrate('meds');
    const persons = s.home.meds_alert.persons || [];
    say(`E ora medicamentelor${persons.length ? ` pentru ${persons.join(', ')}` : ''}. Apasă „Medicamentele de azi”.`, { interrupt: false });
  }
  lastMedsDue = due;
}

// --------------------------------------------------------------- pornire
$('start').addEventListener('click', async () => {
  $('start').remove();
  $('app').hidden = false;
  applyVoiceMode();
  $('say').focus?.();
  // Prima atingere deblochează sunetul; rezumatul automat o dată pe zi.
  const today = new Date().toDateString();
  if (localStorage.getItem('eg_summary_day') !== today && live.state) {
    localStorage.setItem('eg_summary_day', today);
    await actions.summary();
  } else {
    await say('Sunt gata. Atinge un buton; răspunsul este citit cu voce.');
  }
}, { once: true });

fetch('/api/device/self', { cache: 'no-store' }).then((r) => { if (r.status === 401) location.replace('/app/m/'); }).catch(() => {});
live.subscribe(onState);
live.connect();
// Sesiunea rămâne activă cât timp telefonul e folosit.
let lastPing = 0;
document.addEventListener('pointerdown', () => {
  if (!access().session || Date.now() - lastPing < 45000) return;
  lastPing = Date.now();
  api.post('/api/access/ping').catch(() => {});
}, { capture: true });
