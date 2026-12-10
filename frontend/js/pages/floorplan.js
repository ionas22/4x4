// Planul casei: fotografia apartamentului cu camere interactive (lumină, climat, jaluzele, aspirare).
import { api } from '../api.js';
import { icon } from '../icons.js';
import { $, clamp, debounce, esc, fmt1, isNum, switchHtml, toast } from '../ui.js';
import { robotSvg, vacuumCommand, vacuumStatus } from '../vacuum.js';

// Planul este fotografia apartamentului (vedere de sus); camerele sunt contururi în metri peste ea.
const PAD = 0.12; // margine în jurul pozei (m)
const pts = (list) => list.map(([x, y]) => `${x.toFixed(3)},${y.toFixed(3)}`).join(' ');

const LAYERS = [
  ['light', 'bulb', 'Lumini'],
  ['climate', 'thermo', 'Climat'],
  ['blinds', 'blinds', 'Jaluzele'],
  ['vacuum', 'vacuum', 'Aspirator'],
];
const TONES = [['warm', 'Cald', '#ffb347'], ['neutral', 'Neutru', '#fff1d6'], ['cool', 'Rece', '#cfe6ff']];
const TONE_GLOW = { warm: ['#ffd08a', '#ff9a3c'], neutral: ['#fff4dc', '#ffd9a0'], cool: ['#e6f3ff', '#8cc8ff'] };

/** Culoare pentru temperatura țintă: albastru (rece) → chihlimbar (cald). */
function tempColor(t) {
  const f = clamp((t - 17) / 8, 0, 1);
  const a = [80, 170, 255];
  const b = [255, 150, 60];
  return `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * f)).join(',')})`;
}

/** Traseul „du-te-vino" (benzi de 0,45 m) al robotului în zona de curățat, până la progresul p ∈ [0,1]. */
function lawnmower(c, p) {
  const m = 0.2;
  const w = Math.max(0.2, c.w - 2 * m);
  const h = Math.max(0, c.h - 2 * m);
  const lanes = Math.max(1, Math.floor(h / 0.45) + 1);
  const gap = lanes > 1 ? h / (lanes - 1) : 0;
  const total = lanes * w + (lanes - 1) * gap;
  let d = clamp(p, 0, 1) * total;
  const path = [[c.x + m, c.y + m]];
  for (let i = 0; i < lanes; i++) {
    const y = c.y + m + i * gap;
    const x0 = i % 2 ? c.x + m + w : c.x + m;
    const dir = i % 2 ? -1 : 1;
    if (d <= w) { path.push([x0 + dir * d, y]); return path; }
    path.push([x0 + dir * w, y]);
    d -= w;
    if (i < lanes - 1) {
      if (d <= gap) { path.push([x0 + dir * w, y + d]); return path; }
      path.push([x0 + dir * w, y + gap]);
      d -= gap;
    }
  }
  return path;
}

/** Punctul aflat la fracțiunea f din lungimea unei linii frânte. */
function along(path, f) {
  const segs = path.slice(1).map((p, i) => Math.hypot(p[0] - path[i][0], p[1] - path[i][1]));
  let d = clamp(f, 0, 1) * segs.reduce((a, b) => a + b, 0);
  for (let i = 0; i < segs.length; i++) {
    if (d <= segs[i] || i === segs.length - 1) {
      const t = segs[i] ? clamp(d / segs[i], 0, 1) : 1;
      return [path[i][0] + (path[i + 1][0] - path[i][0]) * t, path[i][1] + (path[i + 1][1] - path[i][1]) * t];
    }
    d -= segs[i];
  }
  return path[path.length - 1];
}

const center = (r) => [r.clean.x + r.clean.w / 2, r.clean.y + r.clean.h / 2];

export default {
  mount(root) {
    root.innerHTML = `
      <div class="plan-page">
        <section class="plan-card glass">
          <div class="plan-head">
            <div><h1>Planul casei</h1><div class="sub" id="p-sub">Atinge o cameră ca s-o controlezi</div></div>
            <div class="layers" id="p-layers">${LAYERS.map(([id, ic, l]) => `<button data-layer="${id}">${icon(ic)}${l}</button>`).join('')}</div>
          </div>
          <div class="plan-stage" id="p-stage">
            <svg id="p-svg"></svg>
            <div class="plan-pins" id="p-pins"></div>
            <div class="plan-bot" id="p-bot" hidden>${robotSvg(100, { ring: false })}</div>
          </div>
          <div class="plan-foot" id="p-foot"></div>
        </section>
        <aside class="room-panel glass" id="p-panel"></aside>
      </div>`;

    const q = new URLSearchParams(location.hash.split('?')[1] || '');
    let state = null;
    let layer = LAYERS.some(([id]) => id === q.get('layer')) ? q.get('layer') : 'light';
    let selected = q.get('room');
    let geo = null; // { vb, s, ox, oy } — maparea coordonatelor SVG în pixeli de scenă
    let lastSvg = '';
    let lastPanel = '';
    let lastPins = '';
    let botPos = null;
    let dragging = false;
    // Modificări locale încă netrimise/neconfirmate: le aplicăm peste starea live ca UI-ul să nu „sară".
    const pending = {};

    const stageEl = $('#p-stage', root);
    const svg = $('#p-svg', root);
    const pinsEl = $('#p-pins', root);
    const panel = $('#p-panel', root);
    const bot = $('#p-bot', root);

    const roomsData = () => state?.home?.rooms;
    const rooms = () => (roomsData()?.items || []).map((r) => ({ ...r, ...(pending[r.id] || {}) }));
    const roomById = (id) => rooms().find((r) => r.id === id);
    const roomName = (id) => roomById(id)?.name || id || '—';

    // ------------------------------------------------------------- straturi
    function renderLayers() {
      $('#p-layers', root).querySelectorAll('[data-layer]').forEach((b) => b.classList.toggle('active', b.dataset.layer === layer));
    }
    $('#p-layers', root).addEventListener('click', (e) => {
      const b = e.target.closest('[data-layer]');
      if (!b) return;
      layer = b.dataset.layer;
      renderLayers();
      renderAll();
    });
    renderLayers();

    // ----------------------------------------------------------------- SVG
    // Fiecare cameră primește o „umbră" (întunecare a pozei) și o „nuanță" (culoare, amestec screen).
    function roomLook(r, v) {
      if (layer === 'light') {
        if (!r.light_on) return { shade: 0.5 };
        const b = (r.brightness ?? 100) / 100;
        return { shade: (1 - b) * 0.32, tint: `url(#glow-${r.hw ? 'warm' : r.tone})`, tintOp: 0.25 + 0.45 * b };
      }
      if (layer === 'climate') {
        if (!r.climate_on) return { shade: 0.42 };
        return { shade: 0.12, tint: tempColor(r.target_c), tintOp: 0.4, blend: 'normal' };
      }
      if (layer === 'blinds') {
        if (r.blinds_pct == null) return { shade: 0.38 };
        const closed = 1 - r.blinds_pct / 100;
        return { shade: closed * 0.25, slats: closed * 0.75, tint: '#bfe6ff', tintOp: 0.06 + 0.2 * (1 - closed) };
      }
      const active = v && v.status !== 'docked';
      if (v?.done?.includes(r.id) && active) return { shade: 0.08, tint: '#34c77b', tintOp: 0.3, blend: 'normal' };
      if (v?.room === r.id && active) return { shade: 0.05, tint: '#27d7c7', tintOp: 0.18, blend: 'normal' };
      if (v?.planned?.includes(r.id) && active) return { shade: 0.18, tint: '#27d7c7', tintOp: 0.08, blend: 'normal' };
      return { shade: 0.3 };
    }

    function renderSvg() {
      const data = roomsData();
      if (!data) return;
      const list = rooms();
      const floor = data.floor;
      const v = data.vacuum;
      const vb = [-PAD, -PAD, floor.w + 2 * PAD, floor.h + 2 * PAD];

      const overlays = list.map((r) => {
        const look = roomLook(r, v);
        const poly = pts(r.poly);
        const dim = selected && selected !== r.id ? 0.18 : 0;
        const shade = clamp(look.shade + dim * (1 - look.shade), 0, 0.85);
        return `<g>
          ${shade > 0.005 ? `<polygon points="${poly}" fill="#090b16" opacity="${shade.toFixed(2)}"/>` : ''}
          ${look.slats ? `<polygon points="${poly}" fill="url(#slats)" opacity="${look.slats.toFixed(2)}"/>` : ''}
          ${look.tint ? `<polygon points="${poly}" fill="${look.tint}" opacity="${look.tintOp.toFixed(2)}" style="mix-blend-mode:${look.blend || 'screen'}"/>` : ''}
        </g>`;
      }).join('');

      // Traseul robotului în camera curentă (doar pe stratul Aspirator)
      let trail = '';
      if (layer === 'vacuum' && v && (v.status === 'cleaning' || v.status === 'paused')) {
        const r = roomById(v.room);
        if (r) trail = `<polyline points="${pts(lawnmower(r.clean, v.room_progress))}" fill="none" stroke="#27d7c7" stroke-width=".07" stroke-linejoin="round" stroke-linecap="round" opacity=".75"/>`;
      }

      const sel = list.find((r) => r.id === selected);
      const selPoly = sel ? `<polygon points="${pts(sel.poly)}" fill="none" stroke="#fff" stroke-width=".06" stroke-linejoin="round" style="filter:drop-shadow(0 0 .08px #fff)"/>` : '';
      const hits = list.map((r) => `<polygon class="floor" data-room="${r.id}" points="${pts(r.poly)}" fill="transparent"/>`).join('');
      const [dx, dy] = floor.dock;

      const html = `
        <defs>
          <clipPath id="houseClip"><rect x="0" y="0" width="${floor.w}" height="${floor.h}" rx=".22"/></clipPath>
          ${Object.entries(TONE_GLOW).map(([k, [c0, c1]]) => `<radialGradient id="glow-${k}" cx=".5" cy=".5" r=".65"><stop offset="0" stop-color="${c0}"/><stop offset=".6" stop-color="${c1}" stop-opacity=".75"/><stop offset="1" stop-color="${c1}" stop-opacity=".35"/></radialGradient>`).join('')}
          <pattern id="slats" width=".16" height=".16" patternUnits="userSpaceOnUse"><rect width=".16" height=".085" fill="#0c1222"/></pattern>
        </defs>
        <rect x="-.04" y=".1" width="${floor.w + 0.08}" height="${floor.h}" rx=".3" fill="#000" opacity=".35" style="filter:blur(.12px)"/>
        <g clip-path="url(#houseClip)">
          <image href="${esc(floor.image)}" x="0" y="0" width="${floor.w}" height="${floor.h}" preserveAspectRatio="none"/>
          ${overlays}${trail}
          <circle cx="${dx}" cy="${dy}" r=".2" fill="#27d7c7" opacity=".35"/>
          ${selPoly}${hits}
        </g>
        <rect x="0" y="0" width="${floor.w}" height="${floor.h}" rx=".22" fill="none" stroke="rgba(255,255,255,.45)" stroke-width=".03"/>`;

      const vbStr = vb.map((n) => n.toFixed(3)).join(' ');
      if (svg.getAttribute('viewBox') !== vbStr) svg.setAttribute('viewBox', vbStr);
      if (html !== lastSvg) {
        svg.innerHTML = html;
        lastSvg = html;
      }
      // Maparea viewBox → pixeli (svg-ul folosește „meet": scalare uniformă, centrat)
      const W = stageEl.clientWidth;
      const H = stageEl.clientHeight;
      const s = Math.min(W / vb[2], H / vb[3]);
      geo = { vb, s, ox: (W - vb[2] * s) / 2, oy: (H - vb[3] * s) / 2 };
    }

    const toPx = (x, y) => [geo.ox + (x - geo.vb[0]) * geo.s, geo.oy + (y - geo.vb[1]) * geo.s];

    svg.addEventListener('click', (e) => {
      const f = e.target.closest('[data-room]');
      select(f && f.dataset.room !== selected ? f.dataset.room : null);
    });

    // ----------------------------------------------------------------- pini
    function pinValue(r) {
      if (layer === 'light') return r.light_on ? (r.hw ? 'Aprins' : `${r.brightness}%`) : 'Stins';
      if (layer === 'climate') {
        if (isNum(r.current_c)) return `${fmt1(r.current_c)}°`;
        return r.climate_on ? `→ ${fmt1(r.target_c)}°` : 'Oprit';
      }
      if (layer === 'blinds') return r.blinds_pct == null ? '—' : `${r.blinds_pct}%`;
      const v = roomsData()?.vacuum;
      if (v?.done?.includes(r.id)) return 'Curat';
      if (v?.room === r.id && v.status !== 'docked') return `${Math.round(v.room_progress * 100)}%`;
      return v?.planned?.includes(r.id) && v.status !== 'docked' ? 'În plan' : '';
    }

    function renderPins() {
      if (!geo) return;
      const html = rooms().map((r) => {
        const [x, y] = toPx(...center(r));
        const val = pinValue(r);
        const isSel = r.id === selected;
        return `<button class="room-pin ${isSel ? 'sel' : ''} ${layer === 'light' && r.light_on ? 'lit' : ''}" data-pin="${r.id}" style="left:${x.toFixed(1)}px;top:${y.toFixed(1)}px" title="${esc(r.name)}">
          <span class="pi">${icon(r.icon)}</span>${isSel ? `<span class="pn">${esc(r.name)}</span>` : ''}${val ? `<span class="pv">${esc(val)}</span>` : ''}</button>`;
      }).join('');
      if (html !== lastPins) {
        pinsEl.innerHTML = html;
        lastPins = html;
      }
    }
    pinsEl.addEventListener('click', (e) => {
      const p = e.target.closest('[data-pin]');
      if (p) select(p.dataset.pin === selected ? null : p.dataset.pin);
    });

    // --------------------------------------------------------------- robot
    function renderBot() {
      const data = roomsData();
      const v = data?.vacuum;
      if (!v || !geo) { bot.hidden = true; return; }
      const dock = data.floor.dock;
      let pos;
      if (v.status === 'cleaning' || v.status === 'paused') {
        const r = roomById(v.room);
        // În pauză după baterie scăzută robotul stă la stație
        pos = r && !(v.status === 'paused' && v.charging) ? lawnmower(r.clean, v.room_progress).at(-1) : dock;
      } else if (v.status === 'returning') {
        // Drumul spre stație trece prin ușa camerei în care a fost robotul
        const last = roomById(v.room || v.done?.at(-1));
        const from = botPos || (last ? center(last) : dock);
        const path = last ? [from, last.door, dock] : [from, dock];
        pos = along(path, 1 - v.return_left / (v.return_total || 8));
      } else {
        pos = dock;
      }
      if (v.status !== 'returning') botPos = pos;
      const [x, y] = toPx(...pos);
      bot.hidden = false;
      bot.style.left = `${x.toFixed(1)}px`;
      bot.style.top = `${y.toFixed(1)}px`;
      bot.classList.toggle('spin', v.status === 'cleaning');
    }

    // ------------------------------------------------------------ subsol
    function renderFoot() {
      const list = rooms();
      const data = roomsData();
      const lit = list.filter((r) => r.light_on).length;
      const hw = list.find((r) => r.hw);
      const v = data?.vacuum;
      const st = v ? vacuumStatus(v, roomName) : null;
      $('#p-foot', root).innerHTML = `
        <span class="chip-stat ${lit ? 'warn' : ''}">${icon('bulb')}${lit} ${lit === 1 ? 'lumină aprinsă' : 'lumini aprinse'}</span>
        ${hw && isNum(hw.current_c) ? `<span class="chip-stat">${icon('thermo')}${esc(hw.name)} ${fmt1(hw.current_c)}°</span>` : ''}
        ${st ? `<span class="chip-stat ${v.status === 'docked' ? 'ok' : 'run'}">${icon('vacuum')}${esc(st.title)}</span>` : ''}
        <span class="grow"></span>
        <span class="chip-stat">${icon('floorplan')}${list.length} camere · ${list.reduce((a, r) => a + r.area_m2, 0).toFixed(0)} m²</span>`;
      $('#p-sub', root).textContent = selected ? 'Atinge din nou pentru toată casa' : 'Atinge o cameră ca s-o controlezi';
    }

    // ------------------------------------------------------------- panou
    const rangeHtml = (name, value, fill, fill2, disabled = false) => `<input type="range" class="glass-range" data-range="${name}" min="${name === 'brightness' ? 1 : 0}" max="100" step="1" value="${value}"
      style="--p:${value}%;--fill:${fill};--fill2:${fill2}" ${disabled ? 'disabled' : ''}/>`;

    function overviewHtml() {
      const list = rooms();
      const lit = list.filter((r) => r.light_on).length;
      const v = roomsData()?.vacuum;
      const st = v ? vacuumStatus(v, roomName) : null;
      return `
        <div class="rp-head"><div class="w-ic">${icon('home')}</div>
          <div class="grow"><h2>Toată casa</h2><div class="sub">${list.length} camere · ${list.reduce((a, r) => a + r.area_m2, 0).toFixed(0)} m²</div></div></div>
        <div class="rp-sec pill-glass">
          <div class="rp-row"><span class="rp-ic">${icon('bulb')}</span><div class="grow"><div class="t">Lumini</div><div class="d">${lit ? `${lit} aprinse` : 'Toate stinse'}</div></div>
            <button class="btn sm" data-a="all-off" ${lit ? '' : 'disabled'}>Stinge tot</button></div>
        </div>
        <div class="rp-list">${list.map((r) => `<button class="pill-glass" data-pick="${r.id}"><span class="lamp ${r.light_on ? 'on' : ''}"></span>
          <div class="grow"><div class="n">${esc(r.name)}</div><div class="d">${isNum(r.current_c) ? `${fmt1(r.current_c)}° acum · ` : ''}${r.climate_on ? `țintă ${fmt1(r.target_c)}°` : 'climat oprit'}</div></div>
          <span style="width:16px;height:16px;color:var(--muted)">${icon('chevronRight')}</span></button>`).join('')}</div>
        ${st ? `<div class="rp-sec pill-glass">
          <div class="rp-row"><span class="rp-ic">${icon('vacuum')}</span><div class="grow"><div class="t">${esc(st.title)}</div><div class="d">${esc(st.detail)}</div></div></div>
          <div class="rp-row">
            <button class="btn sm grow" data-vac="${v.status === 'cleaning' ? 'pause' : v.status === 'paused' ? 'resume' : 'start'}">${icon(v.status === 'cleaning' ? 'pause' : 'play')}${v.status === 'cleaning' ? 'Pauză' : v.status === 'paused' ? 'Continuă' : 'Aspiră toată casa'}</button>
            ${v.status !== 'docked' ? `<button class="btn sm" data-vac="dock">${icon('home')}Stație</button>` : ''}
          </div></div>` : ''}`;
    }

    function roomHtml(r) {
      const v = roomsData()?.vacuum;
      const busyVac = v && v.status !== 'docked';
      const glow = TONE_GLOW[r.tone] || TONE_GLOW.warm;
      return `
        <div class="rp-head"><div class="w-ic">${icon(r.icon)}</div>
          <div class="grow"><h2>${esc(r.name)}</h2><div class="sub">${r.area_m2} m² · ${r.hw ? 'senzori reali, lumină pe releu' : 'fără senzor'}</div></div>
          <button class="round-btn pill-glass" data-a="close" title="Toată casa">${icon('x')}</button></div>

        <div class="rp-sec pill-glass">
          <div class="rp-row"><span class="rp-ic">${icon('thermo')}</span><div class="grow"><div class="t">Climat</div><div class="d">${r.hw ? 'Termostatul panoului' : 'Țintă pentru cameră'}</div></div>
            <button data-a="climate">${switchHtml(r.climate_on)}</button></div>
          <div class="rp-temp">
            ${isNum(r.current_c) ? `<div><div class="now">${fmt1(r.current_c)}<small>°C</small></div>
              <div class="small muted" style="margin-top:4px">Acum${isNum(r.hum_pct) ? ` · ${Math.round(r.hum_pct)}%` : ''}</div></div>`
              : '<div class="small muted" style="line-height:1.35">Fără senzor<br/>în cameră</div>'}
            <div class="rp-step"><button data-step="-0.5" ${r.climate_on ? '' : 'disabled'}>−</button><span class="val">${fmt1(r.target_c)}°</span><button data-step="0.5" ${r.climate_on ? '' : 'disabled'}>+</button></div>
          </div>
        </div>

        <div class="rp-sec pill-glass">
          <div class="rp-row"><span class="rp-ic" style="${r.light_on ? 'background:linear-gradient(135deg,#ffd58a,#ff9a3c);color:#3a2000' : ''}">${icon('bulb')}</span>
            <div class="grow"><div class="t">Lumină</div><div class="d">${r.hw ? (r.light_on ? 'Aprinsă · doar pornit/oprit' : 'Stinsă · doar pornit/oprit') : r.light_on ? `${r.brightness}% · ${TONES.find((t) => t[0] === r.tone)?.[1] || ''}` : 'Stinsă'}</div></div>
            <button data-a="light">${switchHtml(r.light_on)}</button></div>
          ${r.dimmable ? `<div class="range-row">${rangeHtml('brightness', r.brightness, glow[0], glow[1], !r.light_on)}<span class="pct" data-pct="brightness">${r.brightness}%</span></div>
          <div class="tones">${TONES.map(([k, l, c]) => `<button data-tone="${k}" class="${r.tone === k ? 'active' : ''}" ${r.light_on ? '' : 'disabled'}><i style="background:${c}"></i>${l}</button>`).join('')}</div>` : ''}
        </div>

        ${r.has_blinds ? `<div class="rp-sec pill-glass">
          <div class="rp-row"><span class="rp-ic">${icon('blinds')}</span><div class="grow"><div class="t">Jaluzele</div><div class="d">${r.blinds_pct === 0 ? 'Închise' : r.blinds_pct === 100 ? 'Deschise complet' : `Deschise ${r.blinds_pct}%`}</div></div></div>
          <div class="range-row">${rangeHtml('blinds_pct', r.blinds_pct, '#bfe6ff', '#6fb6ff')}<span class="pct" data-pct="blinds_pct">${r.blinds_pct}%</span></div>
        </div>` : ''}

        <button class="btn" data-vac="room:${r.id}" ${busyVac ? 'disabled' : ''}>${icon('vacuum')}${busyVac ? 'Aspiratorul lucrează' : 'Aspiră camera'}</button>`;
    }

    function renderPanel() {
      if (dragging) return; // nu rescriem slider-ul sub deget
      const r = selected ? roomById(selected) : null;
      if (selected && !r) selected = null;
      const html = r ? roomHtml(r) : overviewHtml();
      if (html !== lastPanel) {
        panel.innerHTML = html;
        lastPanel = html;
      }
    }

    // ------------------------------------------------------------ comenzi
    const sendPatch = {};
    function patchRoom(id, changes, debounceMs = 0) {
      pending[id] = { ...(pending[id] || {}), ...changes };
      renderAll();
      const send = async () => {
        const body = pending[id];
        if (!body) return;
        try {
          await api.patch(`/api/home/rooms/${id}`, body);
        } catch (e) {
          toast(e.message, 'error');
        } finally {
          // Starea confirmată vine prin WebSocket; renunțăm la suprapunerea locală.
          if (pending[id] === body) delete pending[id];
          renderAll();
        }
      };
      if (!debounceMs) return send();
      sendPatch[id] ||= debounce(send, debounceMs);
      return sendPatch[id]();
    }

    function select(id) {
      selected = id;
      renderAll();
    }

    panel.addEventListener('click', (e) => {
      const r = selected ? roomById(selected) : null;
      const pick = e.target.closest('[data-pick]')?.dataset.pick;
      if (pick) return select(pick);
      const vac = e.target.closest('[data-vac]')?.dataset.vac;
      if (vac) {
        if (vac.startsWith('room:')) return vacuumCommand({ action: 'start', rooms: [vac.slice(5)] }, `Aspiratorul pornește spre ${roomName(vac.slice(5))}`);
        return vacuumCommand({ action: vac }, vac === 'dock' ? 'Robotul se întoarce la stație' : null);
      }
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (a === 'close') return select(null);
      if (a === 'all-off') {
        rooms().filter((x) => x.light_on).forEach((x) => patchRoom(x.id, { light_on: false }));
        return toast('Toate luminile se sting', 'ok', 2000);
      }
      if (!r) return;
      if (a === 'light') return patchRoom(r.id, { light_on: !r.light_on });
      if (a === 'climate') return patchRoom(r.id, { climate_on: !r.climate_on });
      const step = e.target.closest('[data-step]')?.dataset.step;
      if (step) return patchRoom(r.id, { target_c: clamp(Math.round((r.target_c + Number(step)) * 2) / 2, 10, 30) }, 500);
      const tone = e.target.closest('[data-tone]')?.dataset.tone;
      if (tone && tone !== r.tone) return patchRoom(r.id, { tone });
      return undefined;
    });

    // Slider-e: actualizăm local la fiecare mișcare, trimitem la eliberare
    panel.addEventListener('pointerdown', (e) => { if (e.target.matches('.glass-range')) dragging = true; });
    panel.addEventListener('input', (e) => {
      const el = e.target.closest('[data-range]');
      if (!el) return;
      el.style.setProperty('--p', `${el.value}%`);
      const pct = panel.querySelector(`[data-pct="${el.dataset.range}"]`);
      if (pct) pct.textContent = `${el.value}%`;
    });
    panel.addEventListener('change', (e) => {
      const el = e.target.closest('[data-range]');
      if (!el || !selected) return;
      dragging = false;
      patchRoom(selected, { [el.dataset.range]: Number(el.value) });
    });
    const endDrag = () => { if (dragging) { dragging = false; renderPanel(); } };
    window.addEventListener('pointerup', endDrag);

    // ------------------------------------------------------------- ansamblu
    function renderAll() {
      if (!roomsData()) {
        panel.innerHTML = '<div class="empty-state">Se încarcă planul…</div>';
        return;
      }
      renderSvg();
      renderPins();
      renderBot();
      renderFoot();
      renderPanel();
    }

    const onResize = () => { lastPins = ''; renderAll(); };
    window.addEventListener('resize', onResize);

    return {
      update(s) {
        state = s;
        renderAll();
      },
      destroy() {
        window.removeEventListener('resize', onResize);
        window.removeEventListener('pointerup', endDrag);
      },
    };
  },
};
