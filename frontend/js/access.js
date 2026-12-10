// Nivelurile de acces ale panoului: mod dashboard / utilizator / admin (deblocare cu RFID sau PIN).
import { api, live } from './api.js';
import { icon } from './icons.js';
import { $, esc, openModal, toast } from './ui.js';

export const RANK = { guest: 0, user: 1, admin: 2 };
export const LEVEL_NAMES = { guest: 'Mod dashboard', user: 'Utilizator', admin: 'Administrator' };

export function currentAccess() {
  return live.state?.access || { level: 'guest', setup_mode: false, session: null };
}

export function can(needed) {
  if (needed === 'meds') return canMeds();
  if (needed === 'camera') return canCamera();
  return RANK[currentAccess().level] >= RANK[needed];
}

/** Pagina Medicamente: doar vârstnicul intrat cu PIN-ul lui sau administratorul. */
export function canMeds() {
  const acc = currentAccess();
  return acc.meds_access === 'senior' || acc.meds_access === 'admin';
}

/** Camera live: utilizator sau admin, dar nu copiii intrați cu PIN. */
export function canCamera() {
  const acc = currentAccess();
  if (acc.camera_allowed !== undefined) return !!acc.camera_allowed;
  return RANK[acc.level] >= RANK.user;
}

/** Ecranul curent este un telefon asociat (aplicația mobilă), nu panoul din casă. */
export function isDevice() {
  return !!currentAccess().device;
}

export const MEDS_LOCKED_MSG = 'Pagina „Medicamente” este doar pentru persoana vârstnică. Introdu PIN-ul ei.';

/** Fereastra „Apropie cartela" (+ tastatură PIN: cod de admin sau PIN personal fără cartelă). */
export function openUnlock(needed = 'user', reason = '') {
  if (document.querySelector('.rfid-orb')) return;
  const acc = currentAccess();
  let pin = '';
  const startRank = RANK[acc.level];
  const close = openModal(`
    <div style="text-align:center;padding:6px 0 2px">
      <div class="rfid-orb">${icon('fingerprint')}</div>
      <h3 style="margin-top:14px">${isDevice() ? 'Introdu PIN-ul tău' : 'Apropie cartela de cititor'}</h3>
      <div class="small muted" style="margin-top:6px;line-height:1.5">${esc(reason || `Această funcție necesită o cartelă de ${LEVEL_NAMES[needed]?.toLowerCase() || 'utilizator'}.`)}</div>
      <div class="tiny muted" style="margin-top:6px">Acum: ${esc(LEVEL_NAMES[acc.level])}</div>
    </div>
    ${acc.pin_enabled ? `
      <div class="pin-box">
        <div class="pin-dots" id="pin-dots"></div>
        <div class="pin-pad">${['1', '2', '3', '4', '5', '6', '7', '8', '9', 'C', '0', 'OK'].map((k) => `<button data-pin="${k}" class="${k === 'OK' ? 'ok' : ''}">${k === 'C' ? icon('backspace') : k}</button>`).join('')}</div>
      </div>` : ''}
    <div class="foot"><button class="btn ghost" data-a="close">Închide</button></div>`, (m, c) => {
    const dots = () => { const d = $('#pin-dots', m); if (d) d.innerHTML = pin ? '•'.repeat(pin.length) : `<span class="tiny muted">${isDevice() ? 'PIN personal sau cod de admin' : 'sau introdu PIN-ul tău'}</span>`; };
    dots();
    m.addEventListener('click', async (e) => {
      if (e.target.closest('[data-a="close"]')) { c(); return; }
      const k = e.target.closest('[data-pin]')?.dataset.pin;
      if (!k) return;
      if (k === 'C') pin = pin.slice(0, -1);
      else if (k === 'OK') {
        try {
          await api.post('/api/access/pin', { pin });
        } catch (err) { toast(err.message, 'error'); }
        pin = '';
      } else if (pin.length < 8) pin += k;
      dots();
    });
  });
  // Se închide singură când nivelul crește (cartela a fost scanată).
  const startSession = JSON.stringify(acc.session || null);
  const unsub = live.subscribe((s) => {
    const lvl = s?.access?.level || 'guest';
    // Se închide și când alt utilizator de același nivel intră (ex. copil -> vârstnic).
    const changed = RANK[lvl] > startRank || (s?.access?.session && JSON.stringify(s.access.session) !== startSession);
    if (changed || !document.querySelector('.rfid-orb')) {
      unsub();
      if (changed) {
        close();
        toast(`Bun venit${s.access.session?.label ? `, ${s.access.session.label}` : ''} — ${LEVEL_NAMES[lvl]}`, 'ok', 3000);
      }
    }
  });
}

export async function lockNow() {
  try {
    await api.post('/api/access/logout');
    toast('Panou blocat — mod dashboard', 'info', 2500);
  } catch (e) { toast(e.message, 'error'); }
}

/** Ține sesiunea activă cât timp ecranul este folosit (cel mult o dată la 45s). */
export function initActivityPing(root) {
  let last = 0;
  root.addEventListener('pointerdown', () => {
    const acc = currentAccess();
    if (!acc.session || acc.setup_mode) return;
    const now = Date.now();
    if (now - last < 45000) return;
    last = now;
    api.post('/api/access/ping').catch(() => {});
  }, { capture: true });
  document.addEventListener('access:denied', (e) => openUnlock(e.detail?.required_level || 'user'));
}
