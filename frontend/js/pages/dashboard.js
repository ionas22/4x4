// Pagina principală — replică layout-ul din design, alimentată din senzorii reali ai hub-ului.
import { api } from '../api.js';
import { can, currentAccess, lockNow, openUnlock } from '../access.js';
import { icon, wxIcon } from '../icons.js';
import {
  $, barChartSvg, bindDial, clamp, debounce, dialSvg, dueLabel, esc, fmt0, fmt1, fmtDate, fmtDuration,
  guard, isNum, localParts, PALETTE, selectHtml, switchHtml, toast,
} from '../ui.js';

const DAY_NAMES = ['Duminică', 'Luni', 'Marți', 'Miercuri', 'Joi', 'Vineri', 'Sâmbătă'];

const SENSORS = {
  temp_c: { label: 'Temperatură', unit: '°', min: null },
  hum_pct: { label: 'Umiditate', unit: '%', min: 0 },
  gas_raw: { label: 'Gaz MQ-2', unit: '', min: 0 },
};

export default {
  mount(root, { navigate }) {
    root.innerHTML = `
    <div class="dash">
      <section class="dash-col c1">
        <div class="hero" id="d-hero">
          <svg class="room-art" viewBox="0 0 330 212" preserveAspectRatio="xMidYMid slice">
            <defs>
              <linearGradient id="win" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#1b2a55"/><stop offset="1" stop-color="#0b1022"/></linearGradient>
              <linearGradient id="sofa" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#e8ebf2"/><stop offset="1" stop-color="#9aa3b5"/></linearGradient>
              <linearGradient id="floor" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2a2f44"/><stop offset="1" stop-color="#121420"/></linearGradient>
            </defs>
            <rect width="330" height="212" fill="#161a2c"/>
            <rect x="0" y="20" width="330" height="10" fill="#0e1120"/>
            <g fill="url(#win)" stroke="#2c3350" stroke-width="2">
              <rect x="22" y="44" width="70" height="92" rx="2"/><rect x="104" y="44" width="70" height="92" rx="2"/><rect x="186" y="44" width="70" height="92" rx="2"/>
            </g>
            <g fill="#ffd77a" opacity=".75">
              ${Array.from({ length: 46 }, (_, i) => `<rect x="${26 + ((i * 37) % 226)}" y="${70 + ((i * 53) % 60)}" width="2" height="2"/>`).join('')}
            </g>
            <g fill="#2d3a6e" opacity=".9">
              <rect x="30" y="96" width="14" height="40"/><rect x="50" y="84" width="10" height="52"/><rect x="112" y="100" width="18" height="36"/><rect x="136" y="78" width="12" height="58"/><rect x="196" y="92" width="16" height="44"/><rect x="220" y="104" width="22" height="32"/>
            </g>
            <rect x="270" y="40" width="40" height="80" rx="3" fill="#0f1220" stroke="#2c3350"/>
            <rect x="276" y="70" width="28" height="18" rx="2" fill="#2a6cff" opacity=".8"/>
            <rect x="0" y="136" width="330" height="76" fill="url(#floor)"/>
            <ellipse cx="160" cy="170" rx="120" ry="14" fill="#27d7c7" opacity=".12"/>
            <path d="M40 150h170a10 10 0 0 1 10 10v14H30v-14a10 10 0 0 1 10-10Z" fill="url(#sofa)"/>
            <rect x="30" y="140" width="190" height="16" rx="7" fill="#f2f4f8"/>
            <rect x="230" y="160" width="60" height="10" rx="3" fill="#cfd5e3"/>
            <rect x="96" y="178" width="70" height="8" rx="3" fill="#33a5ff" opacity=".55"/>
          </svg>
          <img id="d-cam" alt="" />
          <div class="shade"></div>
          <div class="live" id="d-live"><i></i><span>Cameră</span></div>
          <div class="presence" id="d-presence"></div>
          <div class="cta">
            <div class="cta-icon">${icon('fingerprint')}</div>
            <div class="cta-text">
              <div class="t" id="d-room">Controlează camera <b>dintr-o atingere</b></div>
              <div class="d">Termostat, confort și dispozitive — totul local, fără cloud.</div>
            </div>
            <button class="go" id="d-go">${icon('arrowRight')}</button>
          </div>
        </div>

        <div class="history">
          <div class="card-head" style="margin:0">
            <h2>Istoric <em>senzori</em></h2>
            <button class="dots" id="d-hist-more">•••</button>
          </div>
          <div class="filters">
            ${selectHtml('period', [['24h', 'Ultimele 6 ore'], ['7d', 'Ultimele 7 zile']], '24h')}
            ${selectHtml('sensor', Object.entries(SENSORS).map(([k, v]) => [k, v.label]), 'temp_c')}
          </div>
          <div class="bars" id="d-bars"></div>
          <div class="meters" id="d-meters"></div>
        </div>
      </section>

      <section class="dash-col c2">
        <div class="weather-card" id="d-weather"></div>
        <div class="sun-card" id="d-sun"></div>
        <div class="stat-grid" id="d-stats"></div>
        <div class="task-card" id="d-task"></div>
      </section>

      <section class="dash-col c3">
        <div class="thermo-head">
          <h2>Temperatură</h2>
          <div class="mode-toggle" id="d-mode">
            <button class="heat" data-mode="heat" title="Încălzire">${icon('flame')}</button>
            <button class="cool" data-mode="cool" title="Răcire">${icon('snow')}</button>
          </div>
        </div>
        <div class="sched-row" id="d-sched"></div>
        <div class="dial-wrap" id="d-dial">
          <button class="dial-btn minus" data-step="-0.5">−</button>
          <div id="d-dial-svg"></div>
          <div class="dial-center"><div class="inner">
            <div class="v" id="d-target">—</div>
            <div class="l" id="d-target-l">Temperatură țintă</div>
            <div class="now" id="d-now"></div>
          </div></div>
          <button class="dial-btn plus" data-step="0.5">+</button>
        </div>
        <div class="duo" id="d-duo"></div>
        <div class="devices">
          <div class="card-head" style="margin:0"><h2>Dispozitivele mele</h2><span class="muted" style="width:16px;height:16px">${icon('grid')}</span></div>
          <div class="grid" id="d-devices"></div>
        </div>
      </section>
    </div>`;

    // ------------------------------------------------------------ stare locală
    let state = null;
    let period = '24h';
    let sensor = 'temp_c';
    let history = [];
    let selectedBar = null;
    let taskIndex = 0;
    let dialTarget = null;
    let dialDragging = false;
    const busy = new Set();
    let lastCanUser = null;
    const timers = [];

    // ----------------------------------------------------------- cameră live
    const cam = $('#d-cam', root);
    let camOk = false;
    cam.onload = () => { camOk = true; cam.classList.add('ready'); $('#d-live', root).classList.add('on'); $('#d-live span', root).textContent = 'LIVE'; };
    cam.onerror = () => { camOk = false; cam.classList.remove('ready'); $('#d-live', root).classList.remove('on'); $('#d-live span', root).textContent = 'Cameră offline'; };
    const refreshCam = () => {
      // Camera live este vizibilă doar după deblocarea cu cartelă (nu în modul dashboard).
      if (!can('camera')) {
        camOk = false;
        cam.removeAttribute('src');
        cam.classList.remove('ready');
        $('#d-live', root).classList.remove('on');
        $('#d-live span', root).textContent = 'Cameră blocată';
        return;
      }
      cam.src = `/api/vision/frame?t=${Date.now()}`;
    };
    const go = (hash, level = 'user') => (can(level) ? navigate(hash) : openUnlock(level));
    refreshCam();
    let camTick = 0;
    // Cât timp camera răspunde: cadru nou la 3s; altfel reîncercăm rar (la 15s).
    timers.push(setInterval(() => { if (camOk || ++camTick % 5 === 0) refreshCam(); }, 3000));
    $('#d-go', root).onclick = () => go('#/climat');
    $('#d-hist-more', root).onclick = () => go('#/climat');

    // -------------------------------------------------------------- istoric
    async function loadHistory() {
      const q = period === '24h' ? 'hours=6&bucket_min=60' : 'hours=168&bucket_min=1440';
      try {
        const r = await api.get(`/api/home/history?${q}`);
        history = r.points || [];
      } catch { history = []; }
      selectedBar = null;
      renderBars();
    }

    function renderBars() {
      const host = $('#d-bars', root);
      const cfg = SENSORS[sensor];
      const pts = history.slice(-6);
      if (!pts.length) {
        const cur = state?.sensors?.[sensor];
        host.innerHTML = `<div class="empty">${isNum(cur) ? `Acum: <b style="color:#fff">&nbsp;${fmt1(cur)}${cfg.unit}&nbsp;</b><br/>` : ''}Istoricul se adună automat (un punct pe minut).<br/>Revino peste o oră pentru grafic.</div>`;
        return;
      }
      const values = pts.map((p) => p[sensor]);
      const labels = pts.map((p) => {
        const d = new Date(p.ts * 1000);
        const lp = localParts(d);
        return period === '24h' ? `${String(lp.hh).padStart(2, '0')}` : String(lp.d);
      });
      const finite = values.filter(isNum);
      const min = cfg.min ?? (finite.length ? Math.floor(Math.min(...finite) - 2) : 0);
      const max = finite.length ? Math.ceil(Math.max(...finite) + (sensor === 'gas_raw' ? 20 : 1)) : 1;
      const sel = selectedBar ?? values.length - 1;
      host.innerHTML = barChartSvg({ values, labels, selected: sel, unit: cfg.unit, min, max, w: 310, h: 170 });
      host.querySelectorAll('[data-i]').forEach((r) => r.addEventListener('click', () => { selectedBar = +r.dataset.i; renderBars(); }));
    }

    root.querySelectorAll('.filters select').forEach((sel) => sel.addEventListener('change', () => {
      if (sel.dataset.name === 'period') { period = sel.value; loadHistory(); }
      else { sensor = sel.value; selectedBar = null; renderBars(); }
    }));
    loadHistory();
    timers.push(setInterval(loadHistory, 5 * 60 * 1000));

    // --------------------------------------------------------------- meters
    function meter(color, ic, label, value, pct) {
      const p = clamp(pct, 0, 100);
      return `<div class="meter">
        <div class="ic" style="background:${color};box-shadow:0 0 0 4px ${color}22,0 4px 12px ${color}55">${icon(ic)}</div>
        <div class="body"><div class="lbl">${esc(label)} <span>(${esc(value)})</span></div>
          <div class="track-row"><div class="track"><i style="width:${p}%;background:${color}"></i><b style="left:${p}%;background:${color}"></b></div><span class="pct">${Math.round(p)}%</span></div>
        </div></div>`;
    }

    function renderMeters(s) {
      const sen = s.sensors || {};
      const thr = s.gas_threshold || 400;
      const v = sen.vision || {};
      const presence = sen.pir ? 100 : Math.round((v.confidence || 0) * 100);
      $('#d-meters', root).innerHTML = [
        meter('#23b4ff', 'thermo', 'Temperatură', isNum(sen.temp_c) ? `${fmt1(sen.temp_c)}°C` : '—', isNum(sen.temp_c) ? ((sen.temp_c - 10) / 25) * 100 : 0),
        meter('#ff3f81', 'drop', 'Umiditate', isNum(sen.hum_pct) ? `${fmt0(sen.hum_pct)}%` : '—', sen.hum_pct || 0),
        meter('#ff8a1f', 'gas', sen.mq_warming_up ? 'Gaz (încălzire)' : 'Gaz MQ-2', `${sen.gas_raw ?? '—'}/${thr}`, ((sen.gas_raw || 0) / thr) * 100),
        meter('#8be33c', 'motion', 'Prezență', sen.pir ? 'mișcare' : v.person_present ? 'persoană' : 'liniște', presence),
      ].join('');
      const pres = $('#d-presence', root);
      pres.innerHTML = sen.pir || v.person_present ? `<span class="chip" style="background:rgba(0,0,0,.45)">${icon('motion')}Mișcare</span>` : '';
    }

    // ----------------------------------------------------------------- vreme
    function renderWeather(s) {
      const w = s.home?.weather;
      const box = $('#d-weather', root);
      const today = new Date();
      const dateStr = fmtDate(today, { day: '2-digit', month: '2-digit', year: '2-digit' });
      if (!w || !w.current) {
        box.innerHTML = `<div class="date-pill">Azi (${dateStr})</div><button class="dots" data-go>•••</button>
          <div class="empty-state">${icon('cloud')}Prognoza nu este disponibilă încă.<br/><span class="tiny">${esc(s.home?.weather_error || 'Se descarcă la prima conexiune la internet.')}</span></div>`;
        box.querySelector('[data-go]').onclick = () => go('#/vreme');
        return;
      }
      const c = w.current;
      const d0 = w.daily?.[0];
      const next = (w.daily || []).slice(1, 4);
      const dayName = (iso, i) => {
        if (i === 0) return 'Mâine';
        const d = new Date(`${iso}T12:00:00`);
        return DAY_NAMES[d.getDay()];
      };
      box.innerHTML = `
        <div class="date-pill">Azi (${dateStr})</div>
        <button class="dots" data-go>•••</button>
        <div class="weather-now">
          ${wxIcon(c.icon, c.is_day)}
          <div class="grow">
            <div class="temp">${fmt0(c.temp_c)}<small>/${fmt0(d0?.min_c)}°</small></div>
            <div class="desc ellipsis">${esc(c.desc)} · ${esc(w.location || '')}</div>
          </div>
        </div>
        <div class="forecast">
          ${next.map((d, i) => `<div class="day">${wxIcon(d.icon)}<div class="grow"><div class="n">${dayName(d.date, i)}</div><div class="d ellipsis">${esc(d.desc)}</div></div>
            <div class="t">${fmt0(d.max_c)}°<small> / ${fmt0(d.min_c)}°</small></div></div>`).join('')}
          <button class="more" data-go style="width:100%">${icon('chevronDown')}</button>
        </div>`;
      box.querySelectorAll('[data-go]').forEach((b) => { b.onclick = () => go('#/vreme'); });
    }

    function renderSun(s) {
      const d0 = s.home?.weather?.daily?.[0];
      const box = $('#d-sun', root);
      const hm = (iso) => (iso ? iso.slice(11, 16) : '—');
      let frac = null;
      if (d0?.sunrise && d0?.sunset) {
        const lt = s.home?.local_time;
        const toMin = (iso) => +iso.slice(11, 13) * 60 + +iso.slice(14, 16);
        const now = lt ? toMin(lt) : null;
        if (now !== null) frac = (now - toMin(d0.sunrise)) / (toMin(d0.sunset) - toMin(d0.sunrise));
      }
      const day = frac !== null && frac >= 0 && frac <= 1;
      const f = day ? frac : 0;
      const W = 200, H = 48;
      const x = 10 + f * (W - 20);
      const y = H - 6 - Math.sin(f * Math.PI) * (H - 14);
      box.innerHTML = `
        <svg class="arc" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
          <path d="M10 ${H - 6} Q ${W / 2} ${-H + 22} ${W - 10} ${H - 6}" fill="none" stroke="rgba(255,255,255,.18)" stroke-width="1.2" stroke-dasharray="3 3"/>
          ${day ? `<path d="M10 ${H - 6} Q ${W / 2} ${-H + 22} ${W - 10} ${H - 6}" fill="none" stroke="#fff" stroke-width="1.6" pathLength="100" stroke-dasharray="${f * 100} 100"/>
          <circle cx="${x}" cy="${y}" r="7" fill="#ffb21e" opacity=".25"/><circle cx="${x}" cy="${y}" r="4.5" fill="#ffb21e"/>` : `<circle cx="${W / 2}" cy="12" r="5" fill="#c9cfe0"/><circle cx="${W / 2 + 2.5}" cy="10.5" r="4.4" fill="#222328"/>`}
        </svg>
        <button class="dots">•••</button>
        <div class="times"><span>Răsărit <b>${hm(d0?.sunrise)}</b></span><span>Apus <b>${hm(d0?.sunset)}</b></span></div>`;
      box.querySelector('.dots').onclick = () => go('#/vreme');
    }

    function renderStats(s) {
      const sen = s.sensors || {};
      const c = s.home?.weather?.current;
      const stat = (color, v, unit, l) => `<div class="stat"><i style="background:${color};box-shadow:0 0 8px ${color}"></i><div><div class="v">${v}<small>${unit}</small></div><div class="l">${l}</div></div></div>`;
      $('#d-stats', root).innerHTML = [
        stat('#ff4d5e', fmt1(sen.temp_c), '° C', 'Temp. interior'),
        stat('#ff8a1f', fmt1(c?.temp_c), '° C', 'Temp. exterior'),
        stat('#23b4ff', fmt0(sen.hum_pct), '%', 'Umiditate interior'),
        stat('#9a4dff', fmt0(c?.wind_kmh), ' km/h', 'Vânt'),
      ].join('');
    }

    // ------------------------------------------- card sarcină (player-ul din design)
    function renderTask(s) {
      const n = s.home?.notes;
      const box = $('#d-task', root);
      const todos = n?.upcoming || [];
      const total = (n?.open_todos || 0) + (n?.done_todos || 0);
      const pct = total ? ((n.done_todos || 0) / total) * 100 : 0;
      if (!can('user')) {
        box.innerHTML = `<div class="locked-card"><div class="lk">${icon('lock')}</div>
          <div class="grow"><div class="tt">Mod dashboard</div><div class="ts">Apropie cartela pentru notițe, sarcini și setări</div></div>
          <div class="ctrl"><button class="play" data-a="unlock">${icon('fingerprint')}</button></div></div>
          <div class="meta"><span>${n?.open_todos || 0} sarcini deschise</span><span>Lumini și temperatură disponibile</span></div>`;
        box.querySelector('[data-a="unlock"]').onclick = () => openUnlock('user');
        return;
      }
      if (!todos.length) {
        box.innerHTML = `<div class="top"><div class="thumb">${icon('list')}</div>
          <div class="grow"><div class="tt">Nicio sarcină deschisă</div><div class="ts">Adaugă notițe și lucruri de făcut</div></div>
          <div class="ctrl"><button class="play" data-a="add">${icon('plus')}</button></div></div>
          <div class="progress"><i style="width:${pct}%"></i><b style="left:${pct}%"></b></div>
          <div class="meta"><span>${n?.done_todos || 0} finalizate</span><span>${n?.notes_count || 0} notițe</span></div>`;
      } else {
        taskIndex = ((taskIndex % todos.length) + todos.length) % todos.length;
        const t = todos[taskIndex];
        const due = dueLabel(t.due_at);
        box.innerHTML = `<div class="top"><div class="thumb">${icon(t.priority === 'high' ? 'alert' : 'list')}</div>
          <div class="grow"><div class="tt">${esc(t.title)}</div><div class="ts ellipsis" style="${due.cls === 'overdue' ? 'color:#ff8592' : ''}">${esc(due.text)}</div></div>
          <div class="ctrl">
            <button class="skip" data-a="prev">${icon('skipBack')}</button>
            <button class="play" data-a="done" title="Marchează ca făcut">${icon('check')}</button>
            <button class="skip" data-a="next">${icon('skipFwd')}</button>
          </div></div>
          <div class="progress"><i style="width:${pct}%"></i><b style="left:${pct}%"></b></div>
          <div class="meta"><span>${n.done_todos || 0} / ${total} făcute</span><span>${taskIndex + 1} din ${todos.length} deschise</span></div>`;
      }
      box.querySelectorAll('[data-a]').forEach((b) => b.addEventListener('click', async () => {
        const a = b.dataset.a;
        if (a === 'add') return go('#/notite');
        if (a === 'prev') { taskIndex -= 1; return renderTask(state); }
        if (a === 'next') { taskIndex += 1; return renderTask(state); }
        if (a === 'done') {
          const t = todos[taskIndex];
          await guard(api.patch(`/api/notes/${t.id}`, { done: true }), `„${t.title}” — gata!`);
        }
      }));
    }

    // ------------------------------------------------------------ termostat
    const saveTarget = debounce(async (v) => {
      try {
        await api.put('/api/home/thermostat', { target_c: v });
      } catch (e) { toast(e.message, 'error'); }
    }, 600);

    function renderDial(target, current) {
      $('#d-dial-svg', root).innerHTML = dialSvg(target, current);
      $('#d-target', root).textContent = `${fmt1(target)}°`;
    }

    bindDial(
      $('#d-dial', root),
      () => dialTarget,
      (v) => { dialDragging = true; dialTarget = v; renderDial(v, state?.sensors?.temp_c); },
      (v) => { dialDragging = false; saveTarget(v); },
    );
    root.querySelectorAll('.dial-btn').forEach((b) => b.addEventListener('click', () => {
      if (dialTarget === null) return;
      dialTarget = clamp(dialTarget + Number(b.dataset.step), 10, 30);
      renderDial(dialTarget, state?.sensors?.temp_c);
      saveTarget(dialTarget);
    }));

    $('#d-mode', root).addEventListener('click', async (e) => {
      const b = e.target.closest('[data-mode]');
      if (!b) return;
      const cur = state?.home?.thermostat?.mode;
      const want = b.dataset.mode;
      const next = cur === want ? 'off' : cur === 'auto' ? (want === 'heat' ? 'cool' : 'heat') : want;
      await guard(api.put('/api/home/thermostat', { mode: next }));
    });

    const DEMAND = { heat: ['flame', 'Încălzire'], cool: ['snow', 'Răcire'], idle: ['pause', 'În așteptare'], off: ['power', 'Oprit'] };

    function renderThermo(s) {
      const t = s.home?.thermostat;
      if (!t) return;
      root.querySelectorAll('#d-mode [data-mode]').forEach((b) => {
        b.classList.toggle('on', t.mode === b.dataset.mode || t.mode === 'auto');
      });
      const sc = t.schedule;
      $('#d-sched', root).innerHTML = `
        <button class="time">${icon('clock')}${esc(sc.start)}</button>
        <span class="to">${sc.enabled ? 'Eco până la' : 'Program oprit'}</span>
        <button class="time">${icon('clock')}${esc(sc.end)}</button>`;
      $('#d-sched', root).querySelectorAll('button').forEach((b) => { b.onclick = () => go('#/climat'); });

      if (!dialDragging) {
        dialTarget = t.target_c;
        renderDial(t.target_c, s.sensors?.temp_c);
      }
      $('#d-target-l', root).textContent = t.mode === 'off' ? 'Termostat oprit' : t.period === 'eco' ? 'Țintă eco (noapte)' : 'Temperatură țintă';
      const [dIc, dTxt] = DEMAND[t.demand] || DEMAND.idle;
      $('#d-now', root).innerHTML = `Acum ${fmt1(s.sensors?.temp_c)}° · ${dTxt}`;
      void dIc;

      const delta = t.delta_c;
      const next = t.schedule.enabled ? fmtDuration(t.minutes_to_change) : '—';
      $('#d-duo', root).innerHTML = `
        <div><div class="v">${isNum(delta) ? `${delta > 0 ? '+' : ''}${delta.toFixed(1)}` : '—'}<small>°C</small></div><div class="l">Față de țintă</div></div>
        <div><div class="v">${next}</div><div class="l">${t.period === 'eco' ? 'Până la confort' : 'Până la eco'}</div></div>`;
    }

    // ------------------------------------------------------------ dispozitive
    // [id dispozitiv] -> nivelul minim pentru comandă
    const DEVICE_LEVEL = { lights: 'guest', thermo: 'guest', alarm: 'guest', panel: 'guest' };

    function deviceTile(id, color, ic, name, sub, on) {
      const locked = !can(DEVICE_LEVEL[id]);
      return `<button class="device ${color} ${on && !locked ? 'on' : ''} ${locked ? 'locked' : ''} ${busy.has(id) ? 'busy' : ''}" data-dev="${id}">
        <div class="top"><span>${locked ? 'ADMIN' : on ? 'PORNIT' : 'OPRIT'}</span>${locked ? `<span style="width:13px;height:13px">${icon('lock')}</span>` : switchHtml(on)}</div>
        <div class="ic">${icon(ic)}</div>
        <div><div class="n">${esc(name)}</div><div class="s">${esc(sub)}</div></div>
      </button>`;
    }

    function renderDevices(s) {
      const relayOn = !!s.relay?.active;
      const t = s.home?.thermostat;
      const thermoOn = t && t.mode !== 'off';
      const alarmOn = !!s.alarm?.active;
      const acc = currentAccess();
      const DEM = { heat: 'Încălzire activă', cool: 'Răcire activă', idle: 'În așteptare', off: 'Oprit' };
      $('#d-devices', root).innerHTML = [
        deviceTile('lights', 'orange', 'sun', 'Lumini', relayOn ? 'Aprinse · releu D6' : 'Stinse · releu D6', relayOn),
        deviceTile('thermo', 'blue', 'thermo', 'Termostat', thermoOn ? DEM[t.demand] : 'Oprit', thermoOn),
        deviceTile('alarm', 'purple', alarmOn ? 'alert' : 'shield', 'Alarmă', alarmOn ? (can('user') ? 'Activă · atinge pt. confirmare' : 'Activă · vezi alertele') : 'Totul în regulă', alarmOn),
        deviceTile('panel', 'green', acc.session || acc.setup_mode ? 'unlock' : 'lock', 'Panou', acc.setup_mode ? 'Mod configurare' : acc.session ? `${acc.level === 'admin' ? 'Admin' : 'Utilizator'} · atinge pt. blocare` : 'Dashboard · apropie cartela', !!acc.session || acc.setup_mode),
      ].join('');
    }

    $('#d-devices', root).addEventListener('click', async (e) => {
      const tile = e.target.closest('[data-dev]');
      if (!tile || !state) return;
      const id = tile.dataset.dev;
      if (busy.has(id)) return;
      if (!can(DEVICE_LEVEL[id])) { openUnlock(DEVICE_LEVEL[id]); return; }
      busy.add(id);
      renderDevices(state);
      try {
        if (id === 'lights') {
          const on = !!state.relay?.active;
          await guard(api.post('/api/home/lights', { on: !on }), on ? 'Lumini stinse' : 'Lumini aprinse');
        } else if (id === 'thermo') {
          const on = state.home?.thermostat?.mode !== 'off';
          await guard(api.put('/api/home/thermostat', { mode: on ? 'off' : 'heat' }), on ? 'Termostat oprit' : 'Termostat pornit (încălzire)');
        } else if (id === 'alarm') {
          if (state.alarm?.active && can('user')) await guard(api.post('/api/acknowledge'), 'Alarmă confirmată');
          else navigate('#/alerte');
        } else if (id === 'panel') {
          const acc = currentAccess();
          if (acc.session) await lockNow();
          else if (acc.setup_mode) navigate('#/cartele');
          else openUnlock('user');
        }
      } catch { /* toast afișat deja */ } finally {
        busy.delete(id);
        if (state) renderDevices(state);
      }
    });

    return {
      update(s) {
        state = s;
        const nowUser = can('user');
        if (lastCanUser !== null && nowUser !== lastCanUser) refreshCam();
        lastCanUser = nowUser;
        const room = s.home?.room_name || 'camera';
        $('#d-room', root).innerHTML = `Controlează ${esc(room.toLowerCase())} <b>dintr-o atingere</b>`;
        renderMeters(s);
        renderWeather(s);
        renderSun(s);
        renderStats(s);
        renderTask(s);
        renderThermo(s);
        renderDevices(s);
        if (!history.length) renderBars();
      },
      destroy() { timers.forEach(clearInterval); },
    };
  },
};
