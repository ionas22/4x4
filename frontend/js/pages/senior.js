// Ecranul „Medicamente" al persoanei vârstnice: text mare, următoarea pastilă, butonul „Am luat pastila"
// și istoricul aderenței. Deschis doar vârstnicului (PIN-ul lui) și administratorului.
import { canScanBarcode, scanBarcode } from '../barcode.js';
import { api } from '../api.js';
import { currentAccess } from '../access.js';
import { icon } from '../icons.js';
import { $, confirmModal, esc, fmtTime, guard, localParts, openModal, toast } from '../ui.js';

const DAY_NAMES = ['Duminică', 'Luni', 'Marți', 'Miercuri', 'Joi', 'Vineri', 'Sâmbătă'];
const MONTHS = ['ianuarie', 'februarie', 'martie', 'aprilie', 'mai', 'iunie', 'iulie', 'august', 'septembrie', 'octombrie', 'noiembrie', 'decembrie'];
const SHORT_DAYS = ['Du', 'Lu', 'Ma', 'Mi', 'Jo', 'Vi', 'Sâ'];

const STATUS = {
  taken: { label: 'Luat', cls: 'ok', ic: 'check' },
  missed: { label: 'Ratat', cls: 'bad', ic: 'x' },
  pending: { label: 'Acum', cls: 'now', ic: 'bell' },
  upcoming: { label: 'Urmează', cls: 'later', ic: 'clock' },
};

const pad2 = (n) => String(n).padStart(2, '0');

function greeting(h) {
  if (h < 11) return 'Bună dimineața';
  if (h < 18) return 'Bună ziua';
  return 'Bună seara';
}

function pctColor(p) {
  if (p == null) return 'var(--card-3)';
  if (p >= 90) return 'var(--green)';
  if (p >= 60) return 'var(--yellow)';
  return 'var(--red)';
}

export default {
  mount(root) {
    root.innerHTML = `
      <div class="page-head sr-head">
        <div><h1 id="sr-greet">Medicamente</h1><div class="sub" id="sr-date"></div></div>
        <div class="grow"></div>
        <div class="actions">
          <button class="btn ghost" data-a="history">${icon('calendar')}Istoric</button>
          <button class="btn" data-a="manage">${icon('settings')}Gestionează</button>
        </div>
      </div>
      <div class="sr-grid">
        <div class="card sr-next" id="sr-next"></div>
        <div class="card sr-today"><div class="card-head"><h2>Azi</h2><span class="chip" id="sr-count"></span></div><div id="sr-list" class="sr-list"></div></div>
        <div class="card sr-week"><div class="card-head"><h2>Ultimele 7 zile</h2><span class="chip" id="sr-adh"></span></div><div class="sr-days" id="sr-days"></div></div>
      </div>`;

    let today = null;
    let history = null;
    let lastKey = null;

    async function loadHistory() {
      try {
        history = await api.get('/api/meds/history?days=7');
      } catch { history = null; }
      renderWeek();
    }

    function renderHead() {
      const p = localParts();
      const weekday = new Date(Date.UTC(p.y, p.m - 1, p.d)).getUTCDay();
      const acc = currentAccess();
      const name = acc.meds_access === 'senior' ? acc.session?.label : null;
      $('#sr-greet', root).textContent = `${greeting(p.hh)}${name ? `, ${name}` : ''}!`;
      $('#sr-date', root).textContent = `${DAY_NAMES[weekday]}, ${p.d} ${MONTHS[p.m - 1]} · ${pad2(p.hh)}:${pad2(p.mm)}`;
    }

    function renderNext() {
      const el = $('#sr-next', root);
      if (!today) { el.innerHTML = ''; return; }
      if (!today.meds_count) {
        el.innerHTML = `<div class="sr-empty">${icon('pill')}<div class="sr-big">Niciun medicament programat</div>
          <div class="small muted">${today.seniors?.length ? 'Adaugă-le din „Gestionează”.' : 'Înregistrează întâi persoana vârstnică: Setări → Cartele → Persoane cu PIN, tip Senior.'}</div></div>`;
        return;
      }
      const due = today.items.filter((i) => i.can_confirm && i.status !== 'taken');
      const n = today.next;
      if (due.length) {
        el.innerHTML = `
          <div class="sr-label now">${icon('bell')}E ora medicamentului</div>
          <div class="sr-meds">${due.map((i) => `<div class="sr-med"><span class="sr-time">${esc(i.time)}</span><div><div class="sr-name">${esc(i.name)}</div>${i.dose ? `<div class="sr-dose">${esc(i.dose)}</div>` : ''}${i.notes ? `<div class="tiny muted">${esc(i.notes)}</div>` : ''}</div></div>`).join('')}</div>
          <button class="sr-take" data-a="confirm-now">${icon('check')}Am luat pastila</button>
          <div class="tiny muted" style="text-align:center">Apasă după ce ai luat ${due.length === 1 ? 'medicamentul' : 'toate medicamentele de mai sus'}.</div>`;
        return;
      }
      if (n) {
        el.innerHTML = `
          <div class="sr-label">${icon('clock')}Următorul medicament</div>
          <div class="sr-hero-time">${esc(n.time)}</div>
          <div class="sr-name">${esc(n.name)}</div>
          ${n.dose ? `<div class="sr-dose">${esc(n.dose)}</div>` : ''}
          ${n.notes ? `<div class="small muted" style="margin-top:4px">${esc(n.notes)}</div>` : ''}
          <div class="small muted" style="margin-top:auto">Butonul „Am luat pastila” apare cu ${today.early_confirm_min} de minute înainte.</div>`;
        return;
      }
      const allOk = today.missed === 0;
      el.innerHTML = `<div class="sr-empty ${allOk ? 'ok' : ''}">${icon(allOk ? 'check' : 'info')}
        <div class="sr-big">${allOk ? 'Gata pe azi!' : 'Nu mai sunt medicamente azi'}</div>
        <div class="small muted">${allOk ? 'Toate medicamentele de azi au fost luate.' : `${today.missed} doz${today.missed === 1 ? 'ă ratată' : 'e ratate'} azi.`}</div></div>`;
    }

    function renderList() {
      const el = $('#sr-list', root);
      if (!today) return;
      $('#sr-count', root).textContent = `${today.taken} / ${today.total} luate`;
      if (!today.items.length) { el.innerHTML = `<div class="empty-state">${icon('pill')}Nimic programat azi.</div>`; return; }
      el.innerHTML = today.items.map((i) => {
        const st = STATUS[i.status === 'upcoming' && i.can_confirm ? 'pending' : i.status] || STATUS.upcoming;
        const sub = i.status === 'taken'
          ? `la ${fmtTime(i.taken_at)}${i.confirmed_by ? ` · ${esc(i.confirmed_by)}` : ''}`
          : esc(i.dose || '');
        return `<div class="sr-row ${st.cls}">
          <span class="sr-row-time">${esc(i.time)}</span>
          <div class="grow" style="min-width:0"><div class="sr-row-name ellipsis">${esc(i.name)}</div><div class="tiny muted ellipsis">${sub}</div></div>
          <span class="sr-pill ${st.cls}">${icon(st.ic)}${st.label}</span></div>`;
      }).join('');
    }

    function renderWeek() {
      const el = $('#sr-days', root);
      if (!history) { el.innerHTML = '<div class="empty-state">Se încarcă…</div>'; return; }
      $('#sr-adh', root).textContent = history.adherence_pct == null ? '—' : `${history.adherence_pct}% aderență`;
      el.innerHTML = history.daily.map((d) => {
        const date = new Date(`${d.date}T12:00:00`);
        const total = d.taken + d.missed;
        return `<div class="sr-day">
          <div class="sr-day-bar"><i style="height:${total ? Math.max(8, d.adherence_pct) : 0}%;background:${pctColor(d.adherence_pct)}"></i></div>
          <div class="sr-day-pct">${d.adherence_pct == null ? '—' : `${d.adherence_pct}%`}</div>
          <div class="tiny muted">${SHORT_DAYS[date.getDay()]} ${date.getDate()}</div></div>`;
      }).join('');
    }

    // --------------------------------------------------------------- istoric
    async function historyModal() {
      let data;
      try { data = await api.get('/api/meds/history?days=30'); } catch (e) { toast(e.message, 'error'); return; }
      const rows = data.recent.map((d) => `<div class="card-row">
        <span class="sr-pill ${STATUS[d.status]?.cls || ''}">${icon(STATUS[d.status]?.ic || 'info')}${STATUS[d.status]?.label || d.status}</span>
        <div class="grow" style="min-width:0"><div class="small strong ellipsis">${esc(d.med_name)}</div>
        <div class="tiny muted">${esc(d.slot_date.split('-').reverse().join('.'))} · ${esc(d.slot_time)}${d.status === 'taken' ? ` · luat ${fmtTime(d.taken_at)}${d.confirmed_by ? ` de ${esc(d.confirmed_by)}` : ''}${d.confirmed_via === 'rfid' ? ' (cartelă)' : ''}` : ''}</div></div></div>`).join('');
      openModal(`
        <h3>Istoric aderență · 30 zile</h3>
        <div class="sr-hist-top">
          <div><div class="sr-hist-pct" style="color:${pctColor(data.adherence_pct)}">${data.adherence_pct == null ? '—' : `${data.adherence_pct}%`}</div><div class="tiny muted">aderență totală</div></div>
          <div class="tiny muted" style="line-height:1.6">${data.taken} doze luate<br/>${data.missed} doze ratate</div>
        </div>
        ${data.per_med.length ? `<div class="field-label">Pe medicament</div>${data.per_med.map((m) => `
          <div class="sr-permed"><span class="small grow ellipsis">${esc(m.name)}</span>
            <div class="sr-permed-bar"><i style="width:${m.adherence_pct ?? 0}%;background:${pctColor(m.adherence_pct)}"></i></div>
            <span class="small strong" style="width:38px;text-align:right">${m.adherence_pct == null ? '—' : `${m.adherence_pct}%`}</span></div>`).join('')}` : ''}
        <div class="field-label">Ultimele doze</div>
        <div class="sr-hist-list">${rows || `<div class="empty-state">${icon('pill')}Încă nu există istoric.</div>`}</div>
        <div class="foot"><button class="btn ghost" data-a="close">Închide</button></div>`, (m, close) => {
        m.classList.add('wide');
        m.querySelector('[data-a="close"]').onclick = close;
      });
    }

    // ------------------------------------------------------------ gestionare
    async function manageModal() {
      let meds = [];
      let seniors = [];
      const load = async () => { ({ medications: meds, seniors } = await api.get('/api/meds')); };
      const ownerName = (id) => seniors.find((p) => p.id === id)?.name || '';
      const isAdmin = currentAccess().meds_access === 'admin';
      try { await load(); } catch (e) { toast(e.message, 'error'); return; }
      openModal('<div id="mm"></div>', (m, close) => {
        m.classList.add('wide');
        const host = $('#mm', m);
        const paintList = () => {
          host.innerHTML = `
            <h3>Medicamente programate</h3>
            <div class="sr-hist-list">${meds.length ? meds.map((x) => `<div class="card-row">
              <span style="width:18px;height:18px;color:var(--orange)">${icon('pill')}</span>
              <div class="grow" style="min-width:0"><div class="small strong ellipsis">${esc(x.name)}${x.dose ? ` · <span class="muted">${esc(x.dose)}</span>` : ''}</div>
                <div class="tiny muted">${x.times.map(esc).join(' · ')}${isAdmin && seniors.length > 1 ? ` · ${esc(ownerName(x.person_id))}` : ''}</div></div>
              <button class="icon-btn" data-edit="${x.id}" title="Modifică">${icon('edit')}</button>
              <button class="icon-btn" data-del="${x.id}" title="Șterge">${icon('trash')}</button></div>`).join('')
              : `<div class="empty-state">${icon('pill')}Niciun medicament încă.</div>`}</div>
            <div class="tiny muted" style="line-height:1.5">Medicamentele sunt salvate doar pentru ${isAdmin ? 'persoana vârstnică' : 'tine'}. Se confirmă cu „Am luat pastila” (cu până la 30 min înainte); neconfirmate în 60 min apar ca ratate.</div>
            <div class="foot"><button class="btn ghost" data-a="close">Închide</button><button class="btn primary" data-a="add">${icon('plus')}Adaugă medicament</button></div>`;
        };
        const paintForm = (med) => {
          const times = new Set(med?.times || []);
          let owner = med?.person_id ?? seniors[0]?.id ?? null;
          let h = 8;
          let mi = 0;
          host.innerHTML = `
            <h3>${med ? 'Modifică medicamentul' : 'Medicament nou'}</h3>
            <div class="grid-2">
              <div class="field"><label>Nume</label><input class="input" id="mf-name" maxlength="60" placeholder="ex. Aspirină" value="${esc(med?.name || '')}" /></div>
              <div class="field"><label>Doză</label><input class="input" id="mf-dose" maxlength="40" placeholder="ex. 1 comprimat" value="${esc(med?.dose || '')}" /></div>
            </div>
            ${isAdmin && !med && seniors.length > 1 ? `<div class="field"><label>Pentru</label><div class="seg full" data-seg="owner">${seniors.map((p) => `<button type="button" data-v="${p.id}" class="${p.id === owner ? 'active' : ''}">${esc(p.name)}</button>`).join('')}</div></div>` : ''}
            <div class="field"><label>Observații</label><input class="input" id="mf-notes" maxlength="200" placeholder="ex. după masă" value="${esc(med?.notes || '')}" /></div>
            <div class="field"><label>Cod de bare de pe cutie (opțional — pentru „Ce medicament țin în mână?”)</label>
              <div class="row" style="display:flex;gap:8px"><input class="input" id="mf-barcode" maxlength="64" inputmode="numeric" placeholder="ex. 5941234567890" value="${esc(med?.barcode || '')}" />
              ${canScanBarcode() ? `<button class="btn sm" type="button" data-a="scan">${icon('camera')}Fă o poză</button>` : ''}</div></div>
            <div class="field"><label>Orele din zi</label>
              <div class="sr-times" id="mf-times"></div>
              <div class="row" style="display:flex;gap:8px;align-items:center;margin-top:4px">
                <div class="stepper"><button type="button" data-t="h-">−</button><span class="val" id="mf-h"></span><button type="button" data-t="h+">+</button></div>
                <b>:</b>
                <div class="stepper"><button type="button" data-t="m-">−</button><span class="val" id="mf-m"></span><button type="button" data-t="m+">+</button></div>
                <button class="btn sm" data-a="time-add">${icon('plus')}Adaugă ora</button>
              </div></div>
            <div class="foot"><button class="btn ghost" data-a="back">Înapoi</button><button class="btn primary" data-a="save">${icon('check')}Salvează</button></div>`;
          const paintTimes = () => {
            $('#mf-h', host).textContent = pad2(h);
            $('#mf-m', host).textContent = pad2(mi);
            $('#mf-times', host).innerHTML = times.size
              ? [...times].sort().map((t) => `<span class="chip">${esc(t)}<button data-trm="${esc(t)}" title="Scoate">${icon('x')}</button></span>`).join('')
              : '<span class="tiny muted">Adaugă cel puțin o oră.</span>';
          };
          paintTimes();
          host.onclick = async (e) => {
            const seg = e.target.closest('[data-seg="owner"] button');
            if (seg) {
              owner = Number(seg.dataset.v);
              seg.parentElement.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === seg));
              return;
            }
            const t = e.target.closest('[data-t]')?.dataset.t;
            if (t) {
              if (t === 'h+') h = (h + 1) % 24;
              if (t === 'h-') h = (h + 23) % 24;
              if (t === 'm+') mi = (mi + 5) % 60;
              if (t === 'm-') mi = (mi + 55) % 60;
              paintTimes();
              return;
            }
            const rm = e.target.closest('[data-trm]');
            if (rm) { times.delete(rm.dataset.trm); paintTimes(); return; }
            const a = e.target.closest('[data-a]')?.dataset.a;
            if (a === 'time-add') { times.add(`${pad2(h)}:${pad2(mi)}`); paintTimes(); }
            if (a === 'scan') {
              try {
                const code = await scanBarcode();
                if (code) { $('#mf-barcode', host).value = code; toast(`Cod citit: ${code}`, 'ok', 2000); }
                else toast('Nu am găsit niciun cod de bare în poză. Încearcă mai aproape, cu lumină bună.', 'error');
              } catch (err) { toast(err.message, 'error'); }
            }
            if (a === 'back') { host.onclick = listClick; paintList(); }
            if (a === 'save') {
              const body = {
                name: $('#mf-name', host).value.trim(),
                dose: $('#mf-dose', host).value.trim(),
                notes: $('#mf-notes', host).value.trim(),
                times: [...times].sort(),
                barcode: $('#mf-barcode', host).value.trim(),
              };
              if (isAdmin && !med && owner != null) body.person_id = owner;
              if (!body.name) { toast('Scrie numele medicamentului.', 'error'); return; }
              if (!body.times.length) { toast('Adaugă cel puțin o oră.', 'error'); return; }
              try {
                await guard(med ? api.put(`/api/meds/manage/${med.id}`, body) : api.post('/api/meds/manage', body), 'Medicament salvat');
                await load();
                host.onclick = listClick;
                paintList();
              } catch { /* toast afișat */ }
            }
          };
        };
        const listClick = async (e) => {
          const a = e.target.closest('[data-a]')?.dataset.a;
          if (a === 'close') { close(); return; }
          if (a === 'add') { paintForm(null); return; }
          const ed = e.target.closest('[data-edit]');
          if (ed) { paintForm(meds.find((x) => String(x.id) === ed.dataset.edit)); return; }
          const del = e.target.closest('[data-del]');
          if (del) {
            const med = meds.find((x) => String(x.id) === del.dataset.del);
            close();
            if (await confirmModal('Ștergi medicamentul?', `„${med?.name}” nu mai apare în program. Istoricul aderenței se păstrează.`, 'Șterge', true)) {
              await guard(api.del(`/api/meds/manage/${del.dataset.del}`), 'Medicament șters').catch(() => {});
            }
            manageModal();
          }
        };
        host.onclick = listClick;
        paintList();
      });
    }

    root.addEventListener('click', async (e) => {
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (a === 'history') historyModal();
      if (a === 'manage') manageModal();
      if (a === 'confirm-now') {
        try {
          const r = await api.post('/api/meds/confirm-now');
          if (!r.confirmed) toast('Nimic de confirmat acum', 'info');
        } catch (err) { toast(err.message, 'error'); }
      }
    });

    loadHistory();
    renderHead();

    return {
      update(s) {
        renderHead();
        const t = s?.home?.meds;
        if (!t) return;
        const prevTaken = today ? today.items.filter((i) => i.status === 'taken').length : null;
        today = t;
        renderNext();
        renderList();
        // Reîncarcă aderența doar când se schimbă starea dozelor (nu la fiecare mesaj live).
        const key = `${t.date}|${t.items.map((i) => `${i.med_id}${i.time}${i.status}`).join(',')}`;
        if (key !== lastKey) {
          if (lastKey !== null) loadHistory();
          lastKey = key;
        }
        if (prevTaken !== null && t.taken > prevTaken) toast('Bravo! Medicamentul a fost confirmat.', 'ok', 5000);
      },
    };
  },
};

