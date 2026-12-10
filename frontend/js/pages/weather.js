// Vreme: condiții curente, prognoză orară și pe 7 zile, alegerea localității.
import { api } from '../api.js';
import { icon, wxIcon } from '../icons.js';
import { homeSettings } from '../settings-store.js';
import { $, esc, fmt0, fmtDate, guard, relTime, selectHtml, switchHtml, toast } from '../ui.js';

const DAY_NAMES = ['Dum', 'Lun', 'Mar', 'Mie', 'Joi', 'Vin', 'Sâm'];

export default {
  mount(root) {
    root.innerHTML = `
      <div class="page-head">
        <div><h1>Vremea <em>afară</em></h1><div class="sub" id="w-sub">Prognoză Open-Meteo, păstrată local pentru afișare offline</div></div>
        <div class="grow"></div>
        <div class="actions"><button class="btn" id="w-refresh">${icon('refresh')}Actualizează</button></div>
      </div>
      <div class="page-scroll"><div class="stack">
        <div class="grid-2">
          <div class="card" id="w-now"></div>
          <div class="card" id="w-loc"></div>
        </div>
        <div class="card"><div class="card-head"><h2>Următoarele 24 de ore</h2><span class="tiny muted">Probabilitate precipitații</span></div><div class="hourly" id="w-hourly"></div></div>
        <div class="card"><div class="card-head"><h2>Următoarele 7 zile</h2></div><div class="wx-days" id="w-days"></div></div>
      </div></div>`;

    let data = null;

    async function load() {
      try {
        const r = await api.get('/api/home/weather');
        data = r;
        render();
      } catch (e) { toast(e.message, 'error'); }
    }

    function render() {
      const w = data?.data;
      $('#w-sub', root).textContent = w
        ? `${w.location} · actualizat ${relTime(w.fetched_at)}${data.uplink_online ? '' : ' · offline (date din cache)'}`
        : (data?.error || 'Încă nu există date meteo.');
      if (!w) {
        $('#w-now', root).innerHTML = `<div class="empty-state">${icon('cloud')}${esc(data?.error || 'Prognoza se descarcă automat când hub-ul are acces la internet.')}</div>`;
        $('#w-hourly', root).innerHTML = '';
        $('#w-days', root).innerHTML = '';
        renderLoc();
        return;
      }
      const c = w.current;
      const d0 = w.daily?.[0];
      $('#w-now', root).innerHTML = `
        <div class="wx-hero">${wxIcon(c.icon, c.is_day)}
          <div><div class="t">${fmt0(c.temp_c)}°<small> resimțit ${fmt0(c.feels_c)}°</small></div>
          <div class="muted small" style="margin-top:6px">${esc(c.desc)} · max ${fmt0(d0?.max_c)}° / min ${fmt0(d0?.min_c)}°</div></div>
        </div>
        <div class="kv" style="margin-top:14px;grid-template-columns:repeat(4,1fr)">
          <div class="item"><div class="l">Umiditate</div><div class="v">${fmt0(c.hum_pct)}%</div></div>
          <div class="item"><div class="l">Vânt</div><div class="v">${fmt0(c.wind_kmh)} km/h</div></div>
          <div class="item"><div class="l">Răsărit</div><div class="v">${esc(d0?.sunrise?.slice(11, 16) || '—')}</div></div>
          <div class="item"><div class="l">Apus</div><div class="v">${esc(d0?.sunset?.slice(11, 16) || '—')}</div></div>
        </div>`;

      $('#w-hourly', root).innerHTML = (w.hourly || []).map((h, i) => `
        <div class="h ${i === 0 ? 'now' : ''}"><div>${i === 0 ? 'Acum' : esc(h.time.slice(11, 16))}</div>${wxIcon(h.icon, (() => { const hr = +h.time.slice(11, 13); return hr >= 7 && hr < 18; })())}
          <div class="tt">${fmt0(h.temp_c)}°</div><div class="p">${h.precip_prob ?? 0}%</div></div>`).join('');

      const days = w.daily || [];
      const lo = Math.min(...days.map((d) => d.min_c));
      const hi = Math.max(...days.map((d) => d.max_c));
      const span = hi - lo || 1;
      $('#w-days', root).innerHTML = days.map((d, i) => {
        const dt = new Date(`${d.date}T12:00:00`);
        const left = ((d.min_c - lo) / span) * 100;
        const width = ((d.max_c - d.min_c) / span) * 100;
        return `<div class="wd"><div><b>${i === 0 ? 'Azi' : DAY_NAMES[dt.getDay()]}</b> <span class="muted tiny">${fmtDate(dt, { day: '2-digit', month: '2-digit' })}</span></div>
          ${wxIcon(d.icon)}<div class="muted small ellipsis">${esc(d.desc)}${d.precip_prob ? ` · ${d.precip_prob}%` : ''}</div>
          <div class="small" style="text-align:right"><b>${fmt0(d.max_c)}°</b> <span class="muted">${fmt0(d.min_c)}°</span></div>
          <div class="range"><i style="left:${left}%;width:${Math.max(4, width)}%"></i></div></div>`;
      }).join('');
      renderLoc();
    }

    async function renderLoc() {
      const s = await homeSettings.load();
      const w = s.weather;
      $('#w-loc', root).innerHTML = `
        <div class="card-head"><h2>Localitate</h2><button data-a="toggle" class="row small muted">Prognoză ${switchHtml(w.enabled, 'dark')}</button></div>
        <div class="row" style="margin-bottom:10px">${icon('pin', 'style="width:16px;height:16px;color:var(--orange)"')}<div><div class="strong">${esc(w.location_name)}</div>
          <div class="tiny muted">${w.latitude.toFixed(3)}, ${w.longitude.toFixed(3)}</div></div></div>
        <div class="row"><input class="input" id="w-q" placeholder="Caută oraș (ex. Cluj-Napoca)" autocomplete="off" /><button class="btn primary" data-a="search">${icon('search')}</button></div>
        <div class="geo-results" id="w-results"></div>
        <div class="setting-row" style="margin-top:6px"><div class="label"><div class="t">Interval actualizare</div></div>
          ${selectHtml('refresh', [[15, '15 min'], [30, '30 min'], [60, '1 oră'], [120, '2 ore']], w.refresh_min)}</div>`;
      const q = $('#w-q', root);
      q.addEventListener('keydown', (e) => { if (e.key === 'Enter') search(); });
    }

    async function search() {
      const q = $('#w-q', root)?.value.trim();
      if (!q || q.length < 2) return;
      const box = $('#w-results', root);
      box.innerHTML = '<div class="tiny muted">Se caută…</div>';
      try {
        const r = await api.get(`/api/home/geocode?q=${encodeURIComponent(q)}`);
        if (!r.results.length) { box.innerHTML = '<div class="tiny muted">Nicio localitate găsită.</div>'; return; }
        box.innerHTML = r.results.map((x, i) => `<button data-geo="${i}">${esc(x.name)}<small>${esc([x.admin, x.country].filter(Boolean).join(', '))}</small></button>`).join('');
        box.querySelectorAll('[data-geo]').forEach((b) => b.addEventListener('click', async () => {
          const x = r.results[+b.dataset.geo];
          await guard(homeSettings.save((st) => {
            st.weather.location_name = x.name;
            st.weather.latitude = x.latitude;
            st.weather.longitude = x.longitude;
          }), `Localitate setată: ${x.name}`);
          setTimeout(load, 2500);
          renderLoc();
        }));
      } catch (e) {
        box.innerHTML = `<div class="tiny" style="color:#ff8592">${esc(e.message)}</div>`;
      }
    }

    root.addEventListener('click', async (e) => {
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (a === 'search') search();
      if (a === 'toggle') {
        await guard(homeSettings.save((st) => { st.weather.enabled = !st.weather.enabled; }));
        renderLoc();
      }
    });
    root.addEventListener('change', async (e) => {
      if (e.target.dataset.name === 'refresh') {
        const v = +e.target.value;
        await guard(homeSettings.save((st) => { st.weather.refresh_min = v; }), 'Interval salvat');
      }
    });
    $('#w-refresh', root).onclick = async () => {
      await guard(api.post('/api/home/weather/refresh'), 'Se actualizează prognoza…');
      setTimeout(load, 3000);
    };

    load();
    const timer = setInterval(load, 5 * 60 * 1000);
    return { update() {}, destroy() { clearInterval(timer); } };
  },
};
