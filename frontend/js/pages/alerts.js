// Alerte & notificări: stare alarmă, istoric evenimente filtrabil, confirmare.
import { api } from '../api.js';
import { can } from '../access.js';
import { icon } from '../icons.js';
import { $, esc, fmtDate, fmtTime, guard, relTime, ruleLabel, segHtml } from '../ui.js';

const FILTERS = [['all', 'Toate'], ['unread', 'Necitite'], ['critical', 'Critice'], ['warning', 'Avertizări'], ['info', 'Info']];
const SEV_ICON = { critical: 'alert', warning: 'alert', info: 'info' };
const LEVEL_TXT = { ok: 'Totul este în regulă', warning: 'Avertizare activă', critical: 'Alarmă critică' };

export default {
  mount(root) {
    root.innerHTML = `
      <div class="page-head">
        <div><h1>Alerte <em>&amp; notificări</em></h1><div class="sub">Evenimente de la senzori, confort, mementouri și sistem</div></div>
        <div class="grow"></div>
        <div class="actions"><button class="btn accent" id="a-ack">${icon('check')}Confirmă tot</button></div>
      </div>
      <div class="page-scroll"><div class="stack">
        <div class="grid-2">
          <div class="card alarm-card" id="a-alarm"></div>
          <div class="card" id="a-comfort"></div>
        </div>
        <div class="card">
          <div class="card-head"><div id="a-filters"></div><span class="tiny muted" id="a-count"></span></div>
          <div class="ev-list" id="a-list"></div>
        </div>
      </div></div>`;

    let filter = 'all';
    let events = [];
    let lastMaxId = 0;

    const renderFilters = () => { $('#a-filters', root).innerHTML = segHtml('f', FILTERS, filter); };

    async function load() {
      const sev = ['critical', 'warning', 'info'].includes(filter) ? `&severity=${filter}` : '';
      try { events = (await api.get(`/api/home/events?limit=150${sev}`)).events; } catch { events = []; }
      renderList();
    }

    function renderList() {
      const list = filter === 'unread' ? events.filter((e) => !e.acknowledged) : events;
      $('#a-count', root).textContent = `${list.length} evenimente`;
      if (!list.length) {
        $('#a-list', root).innerHTML = `<div class="empty-state">${icon('bell')}Niciun eveniment în această categorie.</div>`;
        return;
      }
      let lastDay = '';
      $('#a-list', root).innerHTML = list.map((e) => {
        const day = fmtDate(e.timestamp, { weekday: 'long', day: 'numeric', month: 'long' });
        const sep = day !== lastDay ? `<div class="tiny muted" style="margin:8px 2px 2px;text-transform:capitalize">${esc(day)}</div>` : '';
        lastDay = day;
        return `${sep}<div class="ev ${esc(e.severity)} ${e.acknowledged ? '' : 'unread'}">
          <div class="ei">${icon(SEV_ICON[e.severity] || 'info')}</div>
          <div class="grow"><div class="m">${esc(e.message)}</div><div class="r">${esc(ruleLabel(e.rule))}</div></div>
          <div class="time">${fmtTime(e.timestamp)}<br/>${e.acknowledged ? '' : '<span class="dot-new"></span>'}</div>
        </div>`;
      }).join('');
    }

    root.addEventListener('click', (e) => {
      const b = e.target.closest('[data-seg="f"] button');
      if (!b) return;
      filter = b.dataset.v;
      renderFilters();
      load();
    });
    $('#a-ack', root).onclick = async () => {
      await guard(api.post('/api/acknowledge'), 'Toate alertele au fost confirmate');
      load();
    };

    renderFilters();
    load();

    return {
      update(s) {
        // În modul dashboard alertele se pot doar vizualiza.
        $('#a-ack', root).classList.toggle('hidden', !can('user'));
        const a = s.alarm || {};
        const lvl = a.active ? a.level : 'ok';
        $('#a-alarm', root).innerHTML = `<div class="orb ${lvl}">${icon(lvl === 'ok' ? 'shield' : 'alert')}</div>
          <div class="grow"><div class="strong" style="font-size:15px">${LEVEL_TXT[lvl]}</div>
          <div class="small muted" style="margin-top:4px">${a.active ? `Reguli: ${esc((a.active_rules || []).map(ruleLabel).join(', '))}` : `Nod senzori ${esc(s.system?.node?.status || '—')} · ultima telemetrie ${relTime(s.system?.node?.last_seen_at)}`}</div></div>`;

        const c = s.home?.comfort;
        const active = c?.active || [];
        $('#a-comfort', root).innerHTML = `<div class="card-head" style="margin-bottom:8px"><h2>Confort cameră</h2><span class="chip">${c?.alerts_enabled ? 'Alerte pornite' : 'Alerte oprite'}</span></div>
          ${active.length ? active.map((r) => `<div class="small" style="color:var(--orange-2);margin-top:4px">• ${esc(ruleLabel(r))} în afara limitelor</div>`).join('')
            : `<div class="small muted">Temperatura și umiditatea sunt în limitele setate (${c ? `${c.temp_min_c}–${c.temp_max_c}°C, ${c.hum_min_pct}–${c.hum_max_pct}%` : '—'}).</div>`}`;

        const maxId = (s.events || []).reduce((m, e) => Math.max(m, e.id), 0);
        const ackChanged = (s.events || []).some((e) => {
          const known = events.find((x) => x.id === e.id);
          return known && known.acknowledged !== e.acknowledged;
        });
        if (maxId !== lastMaxId || ackChanged) { lastMaxId = maxId; load(); }
      },
    };
  },
};
