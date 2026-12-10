// Climat: setări termostat (moduri, ținte, program eco), limite de confort și grafic 24h.
import { api } from '../api.js';
import { icon } from '../icons.js';
import { homeSettings } from '../settings-store.js';
import {
  $, bindDial, clamp, dialSvg, esc, fmt0, fmt1, fmtDuration, guard, isNum, lineChartSvg, localParts,
  segHtml, stepperHtml, switchHtml, toast,
} from '../ui.js';

const MODES = [['off', 'Oprit', 'power'], ['heat', 'Încălzire', 'flame'], ['cool', 'Răcire', 'snow'], ['auto', 'Auto', 'sparkle']];
const DEMAND = { heat: 'Încălzește', cool: 'Răcește', idle: 'În așteptare', off: 'Oprit' };
const HOURS = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, '0'));
const MINUTES = ['00', '15', '30', '45'];

// Limitele fiecărui stepper: [min, max, pas, unitate]
const STEPS = {
  'thermostat.target_c': [5, 35, 0.5, '°C'],
  'thermostat.eco_target_c': [5, 35, 0.5, '°C'],
  'thermostat.hysteresis_c': [0.1, 3, 0.1, '°C'],
  'comfort.temp_min_c': [-10, 40, 0.5, '°C'],
  'comfort.temp_max_c': [-10, 45, 0.5, '°C'],
  'comfort.hum_min_pct': [0, 100, 5, '%'],
  'comfort.hum_max_pct': [0, 100, 5, '%'],
};

const getPath = (o, p) => p.split('.').reduce((a, k) => a?.[k], o);
const setPath = (o, p, v) => { const ks = p.split('.'); const last = ks.pop(); ks.reduce((a, k) => a[k], o)[last] = v; };

function timeSelect(name, value) {
  const [h, m] = (value || '00:00').split(':');
  const mm = MINUTES.includes(m) ? m : MINUTES[Math.round(+m / 15) % 4];
  return `<span class="row" style="gap:4px" data-time="${name}">
    <span class="select-wrap"><select data-part="h">${HOURS.map((x) => `<option ${x === h ? 'selected' : ''}>${x}</option>`).join('')}</select>${icon('chevronDown')}</span>
    <span class="muted">:</span>
    <span class="select-wrap"><select data-part="m">${MINUTES.map((x) => `<option ${x === mm ? 'selected' : ''}>${x}</option>`).join('')}</select>${icon('chevronDown')}</span>
  </span>`;
}

export default {
  mount(root) {
    root.innerHTML = `
      <div class="page-head">
        <div><h1>Climat <em>&amp; confort</em></h1><div class="sub">Termostat, program eco și limite de alertă pentru cameră</div></div>
        <div class="grow"></div>
        <div class="actions">
          <button class="btn ghost" id="c-reset">${icon('refresh')}Renunță</button>
          <button class="btn primary" id="c-save">${icon('check')}Salvează</button>
        </div>
      </div>
      <div class="page-scroll"><div class="stack">
        <div class="grid-auto">
          <div class="card col" style="gap:12px">
            <div class="card-head" style="margin:0"><h2>Termostat</h2><span class="chip" id="c-demand"></span></div>
            <div class="dial-wrap" id="c-dial">
              <button class="dial-btn minus" data-step="-0.5">−</button>
              <div id="c-dial-svg"></div>
              <div class="dial-center"><div class="inner"><div class="v" id="c-target">—</div><div class="l">Țintă confort</div><div class="now" id="c-now"></div></div></div>
              <button class="dial-btn plus" data-step="0.5">+</button>
            </div>
            <div id="c-mode"></div>
            <div class="kv" id="c-kv"></div>
          </div>

          <div class="card" id="c-form"></div>
        </div>

        <div class="card">
          <div class="card-head">
            <h2>Ultimele 24 de ore</h2>
            <div class="legend"><span><i style="background:#ff8a1f"></i>Temperatură °C</span><span><i style="background:#23b4ff"></i>Umiditate % (÷4)</span><span><i style="background:rgba(139,227,60,.5)"></i>Zonă confort</span></div>
          </div>
          <div class="chart-box" id="c-chart"></div>
        </div>

        <div class="notice">${icon('info')}<div>Termostatul calculează în timp real cererea de <b>încălzire/răcire</b> din temperatura DHT11 (cu histerezis și program eco), iar limitele de confort generează avertizări în pagina <b>Alerte</b>.
          Releul existent (D6) este folosit pentru încuietoare, așa că pentru a comanda fizic un calorifer/AC este nevoie de un al doilea releu sau de o priză smart — logica este pregătită pentru asta.</div></div>
      </div></div>`;

    let state = null;
    let draft = null;
    let dirty = false;

    function renderForm() {
      const d = draft;
      const t = d.thermostat;
      const c = d.comfort;
      $('#c-form', root).innerHTML = `
        <div class="card-head"><h2>Setări</h2><span class="tiny muted" id="c-dirty">${dirty ? 'Modificări nesalvate' : 'Salvat'}</span></div>
        <div class="setting-row"><div class="label"><div class="t">Țintă confort</div><div class="d">Temperatura dorită ziua</div></div>${stepperHtml('thermostat.target_c', fmt1(t.target_c), '°C')}</div>
        <div class="setting-row"><div class="label"><div class="t">Țintă eco (noapte)</div><div class="d">Folosită în intervalul programului eco</div></div>${stepperHtml('thermostat.eco_target_c', fmt1(t.eco_target_c), '°C')}</div>
        <div class="setting-row"><div class="label"><div class="t">Histerezis</div><div class="d">Evită pornirile/opririle repetate</div></div>${stepperHtml('thermostat.hysteresis_c', fmt1(t.hysteresis_c), '°C')}</div>
        <div class="setting-row"><div class="label"><div class="t">Program eco</div><div class="d">${t.schedule.enabled ? `De la ${esc(t.schedule.start)} până la ${esc(t.schedule.end)}` : 'Dezactivat'}</div></div>
          <button data-toggle="thermostat.schedule.enabled">${switchHtml(t.schedule.enabled, 'dark')}</button></div>
        <div class="setting-row ${t.schedule.enabled ? '' : 'hidden'}"><div class="label"><div class="t">Interval eco</div></div>
          ${timeSelect('start', t.schedule.start)}<span class="muted small">→</span>${timeSelect('end', t.schedule.end)}</div>
        <div style="height:6px"></div>
        <div class="card-head" style="margin:6px 0 0"><h2>Limite de confort</h2><button data-toggle="comfort.alerts_enabled" class="row small muted">Alerte ${switchHtml(c.alerts_enabled, 'dark')}</button></div>
        <div class="setting-row"><div class="label"><div class="t">Temperatură min / max</div></div>${stepperHtml('comfort.temp_min_c', fmt1(c.temp_min_c), '°')}${stepperHtml('comfort.temp_max_c', fmt1(c.temp_max_c), '°')}</div>
        <div class="setting-row"><div class="label"><div class="t">Umiditate min / max</div></div>${stepperHtml('comfort.hum_min_pct', fmt0(c.hum_min_pct), '%')}${stepperHtml('comfort.hum_max_pct', fmt0(c.hum_max_pct), '%')}</div>`;
    }

    function renderDial() {
      const v = draft.thermostat.target_c;
      $('#c-dial-svg', root).innerHTML = dialSvg(v, state?.sensors?.temp_c);
      $('#c-target', root).textContent = `${fmt1(v)}°`;
      $('#c-mode', root).innerHTML = segHtml('mode', MODES, draft.thermostat.mode, 'full');
    }

    function markDirty() {
      dirty = true;
      const el = $('#c-dirty', root);
      if (el) el.textContent = 'Modificări nesalvate';
    }

    async function load(force = false) {
      const s = await homeSettings.load(force);
      draft = structuredClone(s);
      dirty = false;
      renderForm();
      renderDial();
    }

    // Steppers, toggles, selecturi de oră
    root.addEventListener('click', (e) => {
      if (!draft) return;
      const stepBtn = e.target.closest('[data-stepper] button');
      if (stepBtn) {
        const path = stepBtn.closest('[data-stepper]').dataset.stepper;
        const [mn, mx, step] = STEPS[path];
        const next = Math.round((clamp(getPath(draft, path) + step * Number(stepBtn.dataset.d), mn, mx)) * 10) / 10;
        setPath(draft, path, next);
        markDirty();
        renderForm();
        if (path === 'thermostat.target_c') renderDial();
        return;
      }
      const tog = e.target.closest('[data-toggle]');
      if (tog) {
        const path = tog.dataset.toggle;
        setPath(draft, path, !getPath(draft, path));
        markDirty();
        renderForm();
        return;
      }
      const seg = e.target.closest('[data-seg="mode"] button');
      if (seg) {
        draft.thermostat.mode = seg.dataset.v;
        markDirty();
        renderDial();
      }
    });
    root.addEventListener('change', (e) => {
      const wrap = e.target.closest('[data-time]');
      if (!wrap || !draft) return;
      const h = wrap.querySelector('[data-part="h"]').value;
      const m = wrap.querySelector('[data-part="m"]').value;
      draft.thermostat.schedule[wrap.dataset.time] = `${h}:${m}`;
      markDirty();
      renderForm();
    });

    bindDial($('#c-dial', root), () => draft?.thermostat.target_c, (v) => {
      if (!draft) return;
      draft.thermostat.target_c = v;
      markDirty();
      renderDial();
      renderForm();
    }, () => {});
    root.querySelectorAll('#c-dial .dial-btn').forEach((b) => b.addEventListener('click', () => {
      if (!draft) return;
      draft.thermostat.target_c = clamp(draft.thermostat.target_c + Number(b.dataset.step), 5, 35);
      markDirty();
      renderDial();
      renderForm();
    }));

    $('#c-save', root).onclick = async () => {
      const c = draft.comfort;
      if (c.temp_min_c >= c.temp_max_c || c.hum_min_pct >= c.hum_max_pct) {
        toast('Limitele minime trebuie să fie sub cele maxime.', 'error');
        return;
      }
      const snapshot = structuredClone(draft);
      await guard(homeSettings.save((st) => {
        st.thermostat = snapshot.thermostat;
        st.comfort = snapshot.comfort;
      }), 'Setările de climat au fost salvate');
      await load();
    };
    $('#c-reset', root).onclick = () => load(true);

    async function loadChart() {
      let pts = [];
      try { pts = (await api.get('/api/home/history?hours=24&bucket_min=30')).points || []; } catch { /* gol */ }
      const box = $('#c-chart', root);
      if (pts.length < 2) {
        box.innerHTML = `<div class="empty-state">${icon('thermo')}Istoricul se construiește (un punct pe minut). Graficul apare după primele ore de funcționare.</div>`;
        return;
      }
      const c = draft?.comfort;
      box.innerHTML = lineChartSvg({
        series: [
          { values: pts.map((p) => p.temp_c), color: '#ff8a1f', fill: true },
          { values: pts.map((p) => (isNum(p.hum_pct) ? p.hum_pct / 4 : null)), color: '#23b4ff' },
        ],
        xLabels: pts.map((p) => { const lp = localParts(new Date(p.ts * 1000)); return `${String(lp.hh).padStart(2, '0')}:${String(lp.mm).padStart(2, '0')}`; }),
        band: c ? [c.temp_min_c, c.temp_max_c] : null,
        w: 860,
        h: 190,
      });
    }

    load().then(loadChart).catch((e) => toast(e.message, 'error'));
    const timer = setInterval(loadChart, 5 * 60 * 1000);

    return {
      update(s) {
        state = s;
        const t = s.home?.thermostat;
        if (!t) return;
        $('#c-demand', root).innerHTML = `${icon(t.demand === 'heat' ? 'flame' : t.demand === 'cool' ? 'snow' : 'pause')}${DEMAND[t.demand] || ''}`;
        $('#c-now', root).textContent = `Acum ${fmt1(s.sensors?.temp_c)}°`;
        $('#c-kv', root).innerHTML = `
          <div class="item"><div class="l">Interior</div><div class="v">${fmt1(s.sensors?.temp_c)}°C</div></div>
          <div class="item"><div class="l">Umiditate</div><div class="v">${fmt0(s.sensors?.hum_pct)}%</div></div>
          <div class="item"><div class="l">Perioadă activă</div><div class="v">${t.period === 'eco' ? 'Eco' : 'Confort'} · ${fmt1(t.target_c)}°</div></div>
          <div class="item"><div class="l">${t.period === 'eco' ? 'Confort în' : 'Eco în'}</div><div class="v">${t.schedule.enabled ? fmtDuration(t.minutes_to_change) : '—'}</div></div>`;
        if (draft && !dirty) renderDial();
      },
      destroy() { clearInterval(timer); },
    };
  },
};
