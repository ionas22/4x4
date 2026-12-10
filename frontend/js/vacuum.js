// Robotul de aspirare: ilustrație, widget și comenzi — folosite pe pagina Acasă și în planul casei.
import { api } from './api.js';
import { icon } from './icons.js';
import { esc, guard, relTime } from './ui.js';

export const VAC_MODES = [['eco', 'Eco'], ['standard', 'Normal'], ['turbo', 'Turbo']];

const batteryColor = (b) => (b < 20 ? '#ff4d5e' : b < 50 ? '#ffb347' : '#34c77b');

/** Robotul văzut de sus, cu inel de baterie în jur. */
export function robotSvg(battery = 100, { ring = true, spin = false } = {}) {
  const r = 46;
  const circ = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(100, battery)) / 100;
  return `<svg viewBox="0 0 100 100">
    <defs>
      <radialGradient id="vbody" cx=".38" cy=".3" r=".8"><stop offset="0" stop-color="#ffffff"/><stop offset=".7" stop-color="#dfe3ea"/><stop offset="1" stop-color="#aab1bf"/></radialGradient>
      <radialGradient id="vtop" cx=".4" cy=".35" r=".7"><stop offset="0" stop-color="#4a4f5c"/><stop offset="1" stop-color="#1b1d24"/></radialGradient>
    </defs>
    ${ring ? `<circle cx="50" cy="50" r="${r}" fill="none" style="stroke:rgba(var(--tint),.12)" stroke-width="3.5"/>
    <circle cx="50" cy="50" r="${r}" fill="none" stroke="${batteryColor(battery)}" stroke-width="3.5" stroke-linecap="round"
      stroke-dasharray="${circ * pct} ${circ}" transform="rotate(-90 50 50)"/>` : ''}
    <g class="brush ${spin ? 'spinning' : ''}" style="transform-origin:24px 26px">
      <path d="M24 26 14 18M24 26l-2-12M24 26l9-6" stroke="#8a93a6" stroke-width="1.6" stroke-linecap="round"/>
    </g>
    <circle cx="50" cy="52" r="36" fill="#000" opacity=".25"/>
    <circle cx="50" cy="50" r="36" fill="url(#vbody)"/>
    <path d="M22 36a33 33 0 0 1 56 0" fill="none" stroke="#9aa2b2" stroke-width="3" stroke-linecap="round"/>
    <circle cx="50" cy="42" r="11" fill="url(#vtop)"/>
    <circle cx="50" cy="42" r="4" fill="#27d7c7" opacity=".9"/>
    <circle cx="50" cy="68" r="3" fill="${spin ? '#27d7c7' : '#9aa2b2'}"/>
  </svg>`;
}

/** Text de stare + detalii pentru widget și panoul din plan. */
export function vacuumStatus(v, roomName) {
  const eta = v.eta_sec != null ? `~${Math.max(1, Math.ceil(v.eta_sec / 60))} min` : '';
  const planned = v.planned?.length || 0;
  const doneN = v.done?.length || 0;
  switch (v.status) {
    case 'cleaning':
      return { title: `Curăță ${roomName(v.room)}`, detail: `${Math.min(doneN + 1, planned)} din ${planned} camere · ${eta} rămase`, chip: ['run', 'Curăță'] };
    case 'paused':
      return { title: 'În pauză', detail: v.note || `${roomName(v.room)} · ${doneN} din ${planned} camere gata`, chip: v.charging ? ['warn', `Se încarcă ${v.battery}%`] : ['warn', 'Pauză'] };
    case 'returning':
      return { title: 'Se întoarce la stație', detail: v.note || `${eta} până la stație`, chip: ['run', 'Revine'] };
    default: {
      const last = v.last_run;
      const detail = last
        ? `Ultima: ${last.rooms.length} camere, ${last.area_m2} m² · ${relTime(last.finished_at)}`
        : 'Gata de curățenie';
      return { title: v.charging ? 'Se încarcă la stație' : 'La stație', detail, chip: v.charging ? ['warn', `${v.battery}%`] : ['ok', `${v.battery}%`] };
    }
  }
}

/** Conținutul widget-ului (pagina Acasă). */
export function vacuumWidgetHtml(v, roomName) {
  if (!v) return '<div class="empty-state">Robotul nu este disponibil.</div>';
  const st = vacuumStatus(v, roomName);
  const active = v.status === 'cleaning' || v.status === 'paused' || v.status === 'returning';
  const playIc = v.status === 'cleaning' ? 'pause' : 'play';
  return `
    <div class="w-head">
      <div class="w-ic" style="background:linear-gradient(135deg,#3ee0c0,#1f9bff)">${icon('vacuum')}</div>
      <div class="grow"><h3>Aspirator robot</h3><div class="w-sub">Mod demonstrativ · stație în ${esc(roomName(v.dock_room))}</div></div>
      <span class="chip-stat ${st.chip[0]}">${icon('battery')}${esc(st.chip[1])}</span>
    </div>
    <div class="vac-body">
      <div class="vac-bot-art ${v.status === 'cleaning' ? 'spin' : ''}">${robotSvg(v.battery, { spin: v.status === 'cleaning' })}</div>
      <div class="vac-info">
        <div class="st">${esc(st.title)}</div>
        <div class="rm">${esc(st.detail)}</div>
        ${active ? `<div class="progress"><i style="width:${v.progress_pct}%"></i></div>
          <div class="pm"><span>${v.progress_pct}% din suprafață</span><span>Baterie ${v.battery}%</span></div>` : ''}
      </div>
    </div>
    <div class="vac-foot">
      <div class="vac-modes">${VAC_MODES.map(([m, l]) => `<button data-vac-mode="${m}" class="${v.mode === m ? 'active' : ''}">${l}</button>`).join('')}</div>
      <span class="grow"></span>
      ${v.status !== 'docked' ? `<button class="round-btn vac-dock" data-vac="dock" title="Trimite la stație">${icon('home')}</button>` : ''}
      <button class="round-btn vac-go" data-vac="toggle" title="${v.status === 'cleaning' ? 'Pauză' : 'Pornește'}">${icon(playIc)}</button>
    </div>`;
}

/** Trimite o comandă robotului; erorile apar ca notificare. */
export function vacuumCommand(body, okMsg) {
  return guard(api.post('/api/home/vacuum', body), okMsg).catch(() => null);
}

/** Delegare de click pentru butoanele [data-vac] / [data-vac-mode] dintr-un container. */
export function bindVacuum(host, getVac) {
  host.addEventListener('click', (e) => {
    const v = getVac();
    if (!v) return;
    const mode = e.target.closest('[data-vac-mode]')?.dataset.vacMode;
    if (mode) {
      if (mode !== v.mode) vacuumCommand({ action: 'mode', mode });
      return;
    }
    const a = e.target.closest('[data-vac]')?.dataset.vac;
    if (!a) return;
    if (a === 'dock') vacuumCommand({ action: 'dock' }, 'Robotul se întoarce la stație');
    else if (a === 'toggle') {
      if (v.status === 'cleaning') vacuumCommand({ action: 'pause' }, 'Curățenie în pauză');
      else if (v.status === 'paused') vacuumCommand({ action: 'resume' }, 'Curățenia continuă');
      else vacuumCommand({ action: 'start' }, 'Curățenie pornită în toată casa');
    } else if (a.startsWith('room:')) {
      vacuumCommand({ action: 'start', rooms: [a.slice(5)] }, 'Curățenie pornită');
    }
  });
}
