// Pagina principală — două ecrane cu glisare (Acasă · Climat & senzori), widget-uri „liquid glass".
import { api } from '../api.js';
import { can, currentAccess, lockNow, openUnlock } from '../access.js';
import { icon, wxIcon } from '../icons.js';
import {
  $, barChartSvg, bindDial, clamp, debounce, dialSvg, dueLabel, esc, fmt0, fmt1, fmtDate, fmtDuration,
  guard, isNum, localParts, selectHtml, switchHtml, toast,
} from '../ui.js';
import { bindVacuum, vacuumWidgetHtml } from '../vacuum.js';
import { display } from '../settings-store.js';

const DAY_NAMES = ['Duminică', 'Luni', 'Marți', 'Miercuri', 'Joi', 'Vineri', 'Sâmbătă'];

const SENSORS = {
  temp_c: { label: 'Temperatură', unit: '°', min: null },
  hum_pct: { label: 'Umiditate', unit: '%', min: 0 },
  gas_raw: { label: 'Gaz MQ-2', unit: '', min: 0 },
};

const SCREENS = [['s1', 'home', 'Acasă'], ['s2', 'thermo', 'Climat & senzori']];
const THEME_OPTS = [['day', 'sun', 'Zi'], ['auto', 'themeAuto', 'Automat (zi între răsărit și apus)'], ['night', 'moon', 'Noapte']];
// Ecranul vizibil se păstrează cât timp panoul rămâne deschis (navigare dus-întors).
let lastScreen = 0;

function greeting(hh) {
  if (hh >= 5 && hh < 12) return 'Bună dimineața';
  if (hh >= 12 && hh < 18) return 'Bună ziua';
  if (hh >= 18 && hh < 23) return 'Bună seara';
  return 'Noapte bună';
}

// Ilustrația camerei când nu există cadru de la cameră (blocată sau offline).
const ROOM_ART = `
  <svg class="room-art" viewBox="0 0 330 212" preserveAspectRatio="xMidYMid slice">
    <defs>
      <linearGradient id="win" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#1b2a55"/><stop offset="1" stop-color="#0b1022"/></linearGradient>
      <linearGradient id="sofa" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#e8ebf2"/><stop offset="1" stop-color="#9aa3b5"/></linearGradient>
      <linearGradient id="floor" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2a2f44"/><stop offset="1" stop-color="#121420"/></linearGradient>
      <linearGradient id="led" x1="0" x2="1"><stop offset="0" stop-color="#ff4fd8"/><stop offset=".35" stop-color="#7b5cff"/><stop offset=".65" stop-color="#23b4ff"/><stop offset="1" stop-color="#ffb347"/></linearGradient>
    </defs>
    <rect width="330" height="212" fill="#161a2c"/>
    <rect x="0" y="0" width="330" height="14" fill="url(#led)" opacity=".55"/>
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
  </svg>`;

/** Inel mic pentru senzori (0–100%). */
function ringSvg(pct, color, ic) {
  const r = 18;
  const c = 2 * Math.PI * r;
  const p = clamp(pct || 0, 0, 100) / 100;
  return `<svg viewBox="0 0 44 44">
    <circle cx="22" cy="22" r="${r}" fill="none" style="stroke:rgba(var(--tint),.12)" stroke-width="4"/>
    <circle cx="22" cy="22" r="${r}" fill="none" stroke="${color}" stroke-width="4" stroke-linecap="round" stroke-dasharray="${c * p} ${c}" transform="rotate(-90 22 22)" style="filter:drop-shadow(0 0 3px ${color})"/>
    <g transform="translate(14 14) scale(.6667)" style="color:var(--text)">${icon(ic).replace('<svg ', '<svg width="24" height="24" ')}</g>
  </svg>`;
}

export default {
  mount(root, { navigate }) {
    root.innerHTML = `
    <div class="home">
      <header class="home-head">
        <div><div class="hello" id="d-hello">Bună ziua</div><div class="date" id="d-date"></div></div>
        <div class="home-tabs glass" id="d-tabs">
          ${SCREENS.map(([id, ic, l], i) => `<button data-screen="${i}">${icon(ic)}${l}</button>`).join('')}
        </div>
        <div class="theme-sw glass" id="d-theme">${THEME_OPTS.map(([id, ic, l]) => `<button data-theme="${id}" title="${l}" aria-label="Temă: ${l}">${icon(ic)}</button>`).join('')}</div>
        <div class="home-clock" id="d-clock">--:--</div>
      </header>

      <div class="home-pager" id="d-pager">
        <section class="home-screen s1">
          <div class="w glass w-cam" id="d-hero">
            ${ROOM_ART}
            <img id="d-cam" alt="" />
            <div class="shade"></div>
            <div class="cam-top">
              <span class="live-chip" id="d-live"><i></i><span>Cameră</span></span>
              <span id="d-presence"></span>
            </div>
            <div class="cam-bottom">
              <div><div class="t" id="d-room">Camera de zi</div><div class="d">Cameră live · totul local, fără cloud</div></div>
              <button class="round-btn" id="d-go" title="Planul casei">${icon('arrowRight')}</button>
            </div>
          </div>

          <div class="w glass w-thermo">
            <div class="w-head">
              <div class="w-ic" style="background:linear-gradient(135deg,var(--orange-2),#ff5a1f)">${icon('thermo')}</div>
              <div class="grow"><h3>Termostat</h3><div class="w-sub" id="d-thermo-sub"></div></div>
              <div class="mode-toggle" id="d-mode">
                <button class="heat" data-mode="heat" title="Încălzire">${icon('flame')}</button>
                <button class="cool" data-mode="cool" title="Răcire">${icon('snow')}</button>
              </div>
            </div>
            <div class="dial-wrap" id="d-dial">
              <button class="dial-btn minus pill-glass" data-step="-0.5">−</button>
              <div id="d-dial-svg"></div>
              <div class="dial-center"><div class="inner">
                <div class="v" id="d-target">—</div>
                <div class="l" id="d-target-l">Temperatură țintă</div>
                <div class="now" id="d-now"></div>
              </div></div>
              <button class="dial-btn plus pill-glass" data-step="0.5">+</button>
            </div>
            <div class="sched-row" id="d-sched"></div>
            <div class="duo pill-glass" id="d-duo"></div>
          </div>

          <div class="w glass w-quick"><div class="tiles" id="d-devices"></div></div>
          <div class="w glass w-vac" id="d-vac"></div>
          <div class="w glass w-wx w-tap" id="d-weather"></div>
        </section>

        <section class="home-screen s2">
          <div class="w glass w-hist">
            <div class="w-head">
              <div class="w-ic" style="background:linear-gradient(135deg,#ff3f81,#9a4dff)">${icon('grid')}</div>
              <div><h3>Istoric senzori</h3><div class="w-sub">Atinge o bară pentru valoare</div></div>
              <div class="filters">
                ${selectHtml('period', [['24h', 'Ultimele 6 ore'], ['7d', 'Ultimele 7 zile']], '24h')}
                ${selectHtml('sensor', Object.entries(SENSORS).map(([k, v]) => [k, v.label]), 'temp_c')}
              </div>
            </div>
            <div class="bars" id="d-bars"></div>
          </div>
          <div class="w glass w-fc" id="d-fc"></div>
          <div class="w glass w-meters">
            <div class="w-head"><div class="grow"><h3>Senzori acum</h3><div class="w-sub" id="d-meters-sub">Nodul Arduino din casă</div></div></div>
            <div class="gauges" id="d-meters"></div>
          </div>
          <div class="w glass w-task" id="d-task"></div>
        </section>
      </div>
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
    const go = (hash, level = 'user') => (can(level) ? navigate(hash) : openUnlock(level));
    const roomName = (id) => state?.home?.rooms?.items?.find((r) => r.id === id)?.name || id || '—';

    // ------------------------------------------------------- ecrane (glisare)
    const pager = $('#d-pager', root);
    // Comutatorul de temă (preferință a acestui ecran)
    const themeSw = $('#d-theme', root);
    const renderTheme = () => themeSw.querySelectorAll('[data-theme]').forEach((b) => b.classList.toggle('active', b.dataset.theme === display.theme));
    themeSw.addEventListener('click', (e) => {
      const b = e.target.closest('[data-theme]');
      if (!b) return;
      display.theme = b.dataset.theme;
      renderTheme();
      toast(b.dataset.theme === 'auto' ? `Temă automată: acum ${display.resolvedTheme === 'day' ? 'zi' : 'noapte'}` : `Temă de ${b.dataset.theme === 'day' ? 'zi' : 'noapte'}`, 'ok', 1800);
    });
    renderTheme();

    const tabs = $('#d-tabs', root);
    function markScreen(i) {
      lastScreen = i;
      tabs.querySelectorAll('[data-screen]').forEach((b) => b.classList.toggle('active', +b.dataset.screen === i));
    }
    function showScreen(i, smooth = true) {
      pager.scrollTo({ left: i * (pager.scrollWidth / SCREENS.length), behavior: smooth ? 'smooth' : 'instant' });
      markScreen(i);
    }
    tabs.addEventListener('click', (e) => {
      const b = e.target.closest('[data-screen]');
      if (b) showScreen(+b.dataset.screen);
    });
    pager.addEventListener('scroll', debounce(() => {
      markScreen(Math.round(pager.scrollLeft / (pager.scrollWidth / SCREENS.length)));
    }, 80));
    // Link direct: #/acasa?s=2 deschide al doilea ecran
    const qs = Number(new URLSearchParams(location.hash.split('?')[1] || '').get('s'));
    if (qs >= 1 && qs <= SCREENS.length) lastScreen = qs - 1;
    requestAnimationFrame(() => showScreen(lastScreen, false));

    // ----------------------------------------------------------- antet & ceas
    function renderClock() {
      const lp = localParts();
      $('#d-clock', root).textContent = `${String(lp.hh).padStart(2, '0')}:${String(lp.mm).padStart(2, '0')}`;
      $('#d-hello', root).textContent = greeting(lp.hh);
      const date = fmtDate(new Date(), { weekday: 'long', day: 'numeric', month: 'long' });
      $('#d-date', root).textContent = date.charAt(0).toUpperCase() + date.slice(1);
    }
    renderClock();
    timers.push(setInterval(renderClock, 10000));

    // ----------------------------------------------------------- cameră live
    const cam = $('#d-cam', root);
    const live = $('#d-live', root);
    let camOk = false;
    cam.onload = () => { camOk = true; cam.classList.add('ready'); live.classList.add('on'); live.lastElementChild.textContent = 'Live'; };
    cam.onerror = () => { camOk = false; cam.classList.remove('ready'); live.classList.remove('on'); live.lastElementChild.textContent = 'Cameră offline'; };
    const refreshCam = () => {
      // Camera live este vizibilă doar după deblocarea cu cartelă (nu în modul dashboard).
      if (!can('camera')) {
        camOk = false;
        cam.removeAttribute('src');
        cam.classList.remove('ready');
        live.classList.remove('on');
        live.lastElementChild.textContent = 'Cameră blocată';
        return;
      }
      cam.src = `/api/vision/frame?t=${Date.now()}`;
    };
    refreshCam();
    let camTick = 0;
    // Cât timp camera răspunde: cadru nou la 3s; altfel reîncercăm rar (la 15s).
    timers.push(setInterval(() => { if (camOk || ++camTick % 5 === 0) refreshCam(); }, 3000));
    $('#d-go', root).onclick = () => navigate('#/casa');
    $('#d-hero', root).addEventListener('click', (e) => {
      if (!e.target.closest('button') && !can('user')) openUnlock('user', 'Camera live este vizibilă după deblocarea panoului.');
    });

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
      const pts = history.slice(-7);
      if (!pts.length) {
        const cur = state?.sensors?.[sensor];
        host.innerHTML = `<div class="empty">${isNum(cur) ? `Acum: <b style="color:var(--text)">&nbsp;${fmt1(cur)}${cfg.unit}&nbsp;</b><br/>` : ''}Istoricul se adună automat (un punct pe minut).<br/>Revino peste o oră pentru grafic.</div>`;
        return;
      }
      const values = pts.map((p) => p[sensor]);
      const labels = pts.map((p) => {
        const lp = localParts(new Date(p.ts * 1000));
        return period === '24h' ? `${String(lp.hh).padStart(2, '0')}:00` : String(lp.d);
      });
      const finite = values.filter(isNum);
      const min = cfg.min ?? (finite.length ? Math.floor(Math.min(...finite) - 2) : 0);
      const max = finite.length ? Math.ceil(Math.max(...finite) + (sensor === 'gas_raw' ? 20 : 1)) : 1;
      const sel = selectedBar ?? values.length - 1;
      host.innerHTML = barChartSvg({ values, labels, selected: sel, unit: cfg.unit, min, max, w: 560, h: 190 });
      host.querySelectorAll('[data-i]').forEach((r) => r.addEventListener('click', () => { selectedBar = +r.dataset.i; renderBars(); }));
    }

    root.querySelectorAll('.filters select').forEach((sel) => sel.addEventListener('change', () => {
      if (sel.dataset.name === 'period') { period = sel.value; loadHistory(); }
      else { sensor = sel.value; selectedBar = null; renderBars(); }
    }));
    loadHistory();
    timers.push(setInterval(loadHistory, 5 * 60 * 1000));

    // --------------------------------------------------------------- senzori
    function renderMeters(s) {
      const sen = s.sensors || {};
      const thr = s.gas_threshold || 400;
      const v = sen.vision || {};
      const presence = sen.pir ? 100 : Math.round((v.confidence || 0) * 100);
      const g = (color, ic, val, unit, label, pct) => `<div class="gauge pill-glass">${ringSvg(pct, color, ic)}
        <div class="grow"><div class="v">${val}<small>${unit}</small></div><div class="l">${esc(label)}</div></div></div>`;
      $('#d-meters', root).innerHTML = [
        g('#23b4ff', 'thermo', fmt1(sen.temp_c), '°C', 'Temperatură', isNum(sen.temp_c) ? ((sen.temp_c - 10) / 25) * 100 : 0),
        g('#ff3f81', 'drop', fmt0(sen.hum_pct), '%', 'Umiditate', sen.hum_pct || 0),
        g('#ff8a1f', 'gas', sen.gas_raw ?? '—', `/${thr}`, sen.mq_warming_up ? 'Gaz (încălzire)' : 'Gaz MQ-2', ((sen.gas_raw || 0) / thr) * 100),
        g('#8be33c', 'motion', sen.pir ? 'Mișcare' : v.person_present ? 'Persoană' : 'Liniște', '', 'Prezență', presence),
      ].join('');
      $('#d-presence', root).innerHTML = sen.pir || v.person_present ? `<span class="live-chip">${icon('motion').replace('<svg ', '<svg width="14" height="14" ')}Mișcare</span>` : '';
      const node = s.system?.node?.status;
      $('#d-meters-sub', root).textContent = node === 'online' ? 'Nodul Arduino · online' : `Nodul Arduino · ${node || 'necunoscut'}`;
    }

    // ----------------------------------------------------------------- vreme
    const dayName = (iso, i) => (i === 0 ? 'Mâine' : DAY_NAMES[new Date(`${iso}T12:00:00`).getDay()]);

    function renderWeather(s) {
      const w = s.home?.weather;
      const box = $('#d-weather', root);
      if (!w || !w.current) {
        box.innerHTML = `<div class="w-head"><h3>Vremea</h3></div>
          <div class="empty-state">${icon('cloud')}Prognoza nu este disponibilă încă.<br/><span class="tiny">${esc(s.home?.weather_error || 'Se descarcă la prima conexiune la internet.')}</span></div>`;
        return;
      }
      const c = w.current;
      const d0 = w.daily?.[0];
      box.innerHTML = `
        <div class="w-head"><div class="grow"><h3>${esc(w.location || 'Vremea')}</h3><div class="w-sub">Afară acum</div></div>
          <span class="muted" style="width:18px;height:18px">${icon('chevronRight')}</span></div>
        <div class="wx-main">${wxIcon(c.icon, c.is_day)}<div><div class="big-temp">${fmt0(c.temp_c)}°</div><div class="wx-desc">${esc(c.desc)}</div></div></div>
        <div class="wx-meta">
          <span class="pill-glass">Max<b>${fmt0(d0?.max_c)}°</b></span>
          <span class="pill-glass">Min<b>${fmt0(d0?.min_c)}°</b></span>
          <span class="pill-glass">Vânt<b>${fmt0(c.wind_kmh)}</b></span>
        </div>`;
    }
    $('#d-weather', root).onclick = () => go('#/vreme');

    function renderForecast(s) {
      const w = s.home?.weather;
      const box = $('#d-fc', root);
      const d0 = w?.daily?.[0];
      const next = (w?.daily || []).slice(1, 4);
      const hm = (iso) => (iso ? iso.slice(11, 16) : '—');
      let frac = null;
      if (d0?.sunrise && d0?.sunset && s.home?.local_time) {
        const toMin = (iso) => +iso.slice(11, 13) * 60 + +iso.slice(14, 16);
        frac = (toMin(s.home.local_time) - toMin(d0.sunrise)) / (toMin(d0.sunset) - toMin(d0.sunrise));
      }
      const day = frac !== null && frac >= 0 && frac <= 1;
      const f = day ? frac : 0;
      const W = 200, H = 50;
      const x = 10 + f * (W - 20);
      const y = H - 6 - Math.sin(f * Math.PI) * (H - 14);
      box.innerHTML = `
        <div class="w-head"><div class="w-ic" style="background:linear-gradient(135deg,#5fd4ff,#3a7bff)">${icon('cloud')}</div>
          <div class="grow"><h3>Prognoză</h3><div class="w-sub">Următoarele zile</div></div></div>
        <div class="fc-days">${next.length ? next.map((d, i) => `<div class="fc-day pill-glass">${wxIcon(d.icon)}
            <div class="grow"><div class="n">${dayName(d.date, i)}</div><div class="d ellipsis">${esc(d.desc)}</div></div>
            <div class="t">${fmt0(d.max_c)}°<small> / ${fmt0(d.min_c)}°</small></div></div>`).join('')
          : '<div class="empty-state">Prognoza apare după prima conexiune la internet.</div>'}</div>
        <div class="sun-box pill-glass">
          <svg class="arc" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
            <path d="M10 ${H - 6} Q ${W / 2} ${-H + 22} ${W - 10} ${H - 6}" fill="none" style="stroke:rgba(var(--tint),.3)" stroke-width="1.2" stroke-dasharray="3 3"/>
            ${day ? `<path d="M10 ${H - 6} Q ${W / 2} ${-H + 22} ${W - 10} ${H - 6}" fill="none" style="stroke:var(--text)" stroke-width="1.6" pathLength="100" stroke-dasharray="${f * 100} 100"/>
            <circle cx="${x}" cy="${y}" r="8" fill="#ffb21e" opacity=".3"/><circle cx="${x}" cy="${y}" r="5" fill="#ffb21e"/>` : `<circle cx="${W / 2}" cy="14" r="6" fill="#dfe4f0"/><circle cx="${W / 2 + 3}" cy="12" r="5.2" fill="#3a3d4a"/>`}
          </svg>
          <div class="times"><span>Răsărit <b>${hm(d0?.sunrise)}</b></span><span>Apus <b>${hm(d0?.sunset)}</b></span></div>
        </div>`;
    }
    $('#d-fc', root).addEventListener('click', () => go('#/vreme'));

    // ------------------------------------------------------------- sarcini
    function renderTask(s) {
      const n = s.home?.notes;
      const box = $('#d-task', root);
      const todos = n?.upcoming || [];
      const total = (n?.open_todos || 0) + (n?.done_todos || 0);
      const pct = total ? ((n.done_todos || 0) / total) * 100 : 0;
      const head = `<div class="w-head"><div class="grow"><h3>Sarcini</h3><div class="w-sub">${n?.open_todos || 0} deschise · ${n?.done_todos || 0} făcute</div></div></div>`;
      if (!can('user')) {
        box.innerHTML = `${head}<div class="locked-card"><div class="lk pill-glass">${icon('lock')}</div>
          <div class="grow"><div class="tt">Mod dashboard</div><div class="ts">Apropie cartela pentru notițe și sarcini</div></div></div>
          <div class="ctrl"><button class="play" data-a="unlock">${icon('fingerprint')}</button></div>`;
      } else if (!todos.length) {
        box.innerHTML = `${head}<div class="top"><div class="thumb">${icon('list')}</div>
          <div class="grow"><div class="tt">Nicio sarcină deschisă</div><div class="ts">Adaugă notițe și lucruri de făcut</div></div></div>
          <div class="progress"><i style="width:${pct}%"></i></div>
          <div class="ctrl"><button class="play" data-a="add">${icon('plus')}</button></div>`;
      } else {
        taskIndex = ((taskIndex % todos.length) + todos.length) % todos.length;
        const t = todos[taskIndex];
        const due = dueLabel(t.due_at);
        box.innerHTML = `${head}<div class="top"><div class="thumb">${icon(t.priority === 'high' ? 'alert' : 'list')}</div>
          <div class="grow"><div class="tt">${esc(t.title)}</div><div class="ts ellipsis" style="${due.cls === 'overdue' ? 'color:#ff8592' : ''}">${esc(due.text)}</div></div></div>
          <div class="progress"><i style="width:${pct}%"></i></div>
          <div class="meta"><span>${taskIndex + 1} din ${todos.length}</span><span>${Math.round(pct)}% gata</span></div>
          <div class="ctrl">
            <button class="skip pill-glass" data-a="prev">${icon('skipBack')}</button>
            <button class="play" data-a="done" title="Marchează ca făcut">${icon('check')}</button>
            <button class="skip pill-glass" data-a="next">${icon('skipFwd')}</button>
          </div>`;
      }
      box.querySelectorAll('[data-a]').forEach((b) => b.addEventListener('click', async () => {
        const a = b.dataset.a;
        if (a === 'unlock') return openUnlock('user');
        if (a === 'add') return go('#/notite');
        if (a === 'prev') { taskIndex -= 1; return renderTask(state); }
        if (a === 'next') { taskIndex += 1; return renderTask(state); }
        if (a === 'done') {
          const t = todos[taskIndex];
          await guard(api.patch(`/api/notes/${t.id}`, { done: true }), `„${t.title}” — gata!`).catch(() => {});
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
      $('#d-dial-svg', root).innerHTML = dialSvg(target, current, 224);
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
      await guard(api.put('/api/home/thermostat', { mode: next })).catch(() => {});
    });

    const DEMAND = { heat: 'Încălzește', cool: 'Răcește', idle: 'În așteptare', off: 'Oprit' };

    function renderThermo(s) {
      const t = s.home?.thermostat;
      if (!t) return;
      root.querySelectorAll('#d-mode [data-mode]').forEach((b) => {
        b.classList.toggle('on', t.mode === b.dataset.mode || t.mode === 'auto');
      });
      $('#d-thermo-sub', root).textContent = `${s.home?.room_name || 'Camera de zi'} · ${DEMAND[t.demand] || DEMAND.idle}`;
      const sc = t.schedule;
      $('#d-sched', root).innerHTML = `
        <button class="time pill-glass">${icon('clock')}${esc(sc.start)}</button>
        <span class="to">${sc.enabled ? 'Eco până la' : 'Program oprit'}</span>
        <button class="time pill-glass">${icon('clock')}${esc(sc.end)}</button>`;
      $('#d-sched', root).querySelectorAll('button').forEach((b) => { b.onclick = () => go('#/climat'); });

      if (!dialDragging) {
        dialTarget = t.target_c;
        renderDial(t.target_c, s.sensors?.temp_c);
      }
      $('#d-target-l', root).textContent = t.mode === 'off' ? 'Termostat oprit' : t.period === 'eco' ? 'Țintă eco (noapte)' : 'Temperatură țintă';
      $('#d-now', root).textContent = `Acum ${fmt1(s.sensors?.temp_c)}°`;

      const delta = t.delta_c;
      const next = t.schedule.enabled ? fmtDuration(t.minutes_to_change) : '—';
      $('#d-duo', root).innerHTML = `
        <div><div class="v">${isNum(delta) ? `${delta > 0 ? '+' : ''}${delta.toFixed(1)}` : '—'}<small>°C</small></div><div class="l">Față de țintă</div></div>
        <div><div class="v">${next}</div><div class="l">${t.period === 'eco' ? 'Până la confort' : 'Până la eco'}</div></div>`;
    }

    // ------------------------------------------------------- comenzi rapide
    function tile(id, color, ic, name, sub, on, stateLabel, withSwitch = true) {
      return `<button class="tile pill-glass ${color} ${on ? 'on' : ''} ${busy.has(id) ? 'busy' : ''}" data-dev="${id}">
        <div class="tl-top"><span class="tl-ic">${icon(ic)}</span>${withSwitch ? switchHtml(on) : `<span class="tl-state">${esc(stateLabel)}</span>`}</div>
        <div><div class="n">${esc(name)}</div><div class="s">${esc(sub)}</div></div>
      </button>`;
    }

    function renderDevices(s) {
      const relayOn = !!s.relay?.active;
      const alarmOn = !!s.alarm?.active;
      const acc = currentAccess();
      const rooms = s.home?.rooms?.items || [];
      const lit = rooms.filter((r) => r.light_on).length;
      $('#d-devices', root).innerHTML = [
        tile('lights', 'orange', 'bulb', 'Lumini', relayOn ? `Aprinse · ${s.home?.room_name || 'camera de zi'}` : 'Stinse', relayOn),
        tile('alarm', alarmOn ? 'red' : 'purple', alarmOn ? 'alert' : 'shield', 'Alarmă', alarmOn ? (can('user') ? 'Activă · atinge pt. confirmare' : 'Activă · vezi alertele') : 'Totul în regulă', alarmOn, alarmOn ? 'Activă' : 'OK', false),
        tile('plan', 'blue', 'floorplan', 'Planul casei', `${lit} ${lit === 1 ? 'lumină aprinsă' : 'lumini aprinse'} · ${rooms.length} camere`, lit > 0, 'Deschide', false).replace('class="tile ', 'class="tile photo '),
        tile('panel', 'green', acc.session || acc.setup_mode ? 'unlock' : 'lock', 'Panou', acc.setup_mode ? 'Mod configurare' : acc.session ? `${acc.level === 'admin' ? 'Admin' : 'Utilizator'} · atinge pt. blocare` : 'Apropie cartela', !!acc.session || acc.setup_mode, acc.session ? 'Deblocat' : 'Blocat', false),
      ].join('');
    }

    $('#d-devices', root).addEventListener('click', async (e) => {
      const el = e.target.closest('[data-dev]');
      if (!el || !state) return;
      const id = el.dataset.dev;
      if (busy.has(id)) return;
      if (id === 'plan') { navigate('#/casa'); return; }
      busy.add(id);
      renderDevices(state);
      try {
        if (id === 'lights') {
          const on = !!state.relay?.active;
          await guard(api.post('/api/home/lights', { on: !on }), on ? 'Lumini stinse' : 'Lumini aprinse');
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

    // ------------------------------------------------------------- aspirator
    bindVacuum($('#d-vac', root), () => state?.home?.rooms?.vacuum);
    function renderVacuum(s) {
      $('#d-vac', root).innerHTML = vacuumWidgetHtml(s.home?.rooms?.vacuum, roomName);
    }

    return {
      update(s) {
        state = s;
        const nowUser = can('user');
        if (lastCanUser !== null && nowUser !== lastCanUser) refreshCam();
        lastCanUser = nowUser;
        $('#d-room', root).textContent = s.home?.room_name || 'Camera de zi';
        renderClock();
        renderMeters(s);
        renderWeather(s);
        renderForecast(s);
        renderTask(s);
        renderThermo(s);
        renderDevices(s);
        renderVacuum(s);
        if (!history.length) renderBars();
      },
      destroy() { timers.forEach(clearInterval); },
    };
  },
};
