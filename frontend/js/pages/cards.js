// Configurare cartele RFID — pagină de admin protejată suplimentar de codul de administrator.
import { api, live } from '../api.js';
import { icon } from '../icons.js';
import { $, confirmModal, esc, guard, openModal, segHtml, toast } from '../ui.js';

// Rolurile interne ale hub-ului -> nivelul din panou
const CARD_ROLES = [['senior', 'Utilizator'], ['caregiver', 'Administrator']];
const ROLE_LEVEL = { senior: 'user', caregiver: 'admin', parent: 'admin' };
// Persoane fără cartelă: intră doar cu PIN personal, mereu ca Utilizator
const PERSON_ROLES = [['child', 'Copil'], ['senior', 'Senior'], ['adult', 'Adult']];
const PERSON_ROLE_NAMES = Object.fromEntries(PERSON_ROLES);

function padHtml() {
  return `<div class="pin-box" style="border:0;padding-top:4px">
    <div class="pin-dots" id="pad-dots"></div>
    <div class="pin-pad">${['1', '2', '3', '4', '5', '6', '7', '8', '9', 'C', '0', 'OK'].map((k) => `<button data-pin="${k}" class="${k === 'OK' ? 'ok' : ''}">${k === 'C' ? icon('backspace') : k}</button>`).join('')}</div>
  </div>`;
}

/** Leagă tastatura numerică: onSubmit(cod) se apelează la OK. */
function bindPad(box, hint, onSubmit) {
  let code = '';
  const dots = () => { $('#pad-dots', box).innerHTML = code ? '•'.repeat(code.length) : `<span class="tiny muted">${esc(hint)}</span>`; };
  dots();
  box.addEventListener('click', async (e) => {
    const k = e.target.closest('[data-pin]')?.dataset.pin;
    if (!k) return;
    if (k === 'C') code = code.slice(0, -1);
    else if (k === 'OK') {
      if (code.length < 4) { toast('Codul are 4–8 cifre.', 'error'); return; }
      const c = code;
      code = '';
      dots();
      await onSubmit(c);
      return;
    } else if (code.length < 8) code += k;
    dots();
  });
  return { reset: () => { code = ''; dots(); } };
}

export default {
  mount(root, { navigate }) {
    root.innerHTML = `
      <div class="page-head">
        <button class="icon-btn" id="c-back" title="Înapoi la Setări">${icon('chevronLeft')}</button>
        <div><h1>Configurare <em>cartele RFID</em></h1><div class="sub">Cartele și persoane cu PIN · zonă protejată de codul de administrator</div></div>
        <div class="grow"></div>
        <div class="actions" id="c-actions"></div>
      </div>
      <div class="page-scroll" id="c-body"></div>`;
    $('#c-back', root).onclick = () => navigate('#/setari');

    let state = null;
    let view = null;
    let gateFor = null;
    let persons = null;
    let personsFor = null;

    async function loadPersons() {
      try {
        persons = (await api.get('/api/persons')).persons;
      } catch { persons = persons || []; }
      if (view === 'cards') renderCards();
    }

    function personsHtml() {
      const list = persons || [];
      return `<div class="card">
        <div class="card-head"><h2>Persoane cu PIN</h2><button class="btn sm primary" data-a="person-add">${icon('plus')}Adaugă</button></div>
        <div class="tiny muted" style="margin:-4px 0 10px;line-height:1.5">Pentru cine nu are cartelă (ex. copiii): intră cu un PIN personal și primește nivel <b style="color:#8fd6ff">Utilizator</b>. Mai puțin sigur decât cartela — oricine vede PIN-ul tastat poate intra.</div>
        ${persons === null ? '<div class="empty-state">Se încarcă…</div>' : list.length ? list.map((p) => `
          <div class="card-row"><span style="width:18px;height:18px;color:var(--muted)">${icon('user')}</span>
            <div class="grow"><div class="small strong ellipsis">${esc(p.name)}</div><div class="tiny muted">${esc(PERSON_ROLE_NAMES[p.role] || p.role)} · doar PIN</div></div>
            <span class="role-pill user">Utilizator</span>
            <button class="icon-btn" data-pin-edit="${p.id}" data-label="${esc(p.name)}" title="Schimbă PIN-ul">${icon('edit')}</button>
            <button class="icon-btn" data-pdel="${p.id}" data-label="${esc(p.name)}" title="Șterge">${icon('trash')}</button></div>`).join('')
          : `<div class="empty-state">${icon('users')}Nicio persoană fără cartelă.</div>`}
      </div>`;
    }

    // ----------------------------------------------- poarta: setare / introducere cod
    function renderGate(acc) {
      const setting = !acc.code_configured;
      let first = null;
      $('#c-actions', root).innerHTML = '';
      $('#c-body', root).innerHTML = `
        <div class="card" style="max-width:420px;margin:0 auto;text-align:center">
          <div class="rfid-orb" style="width:64px;height:64px">${icon('lock')}</div>
          <h2 style="justify-content:center;margin-top:12px" id="g-title">${setting ? 'Setează codul de administrator' : 'Introdu codul de administrator'}</h2>
          <div class="small muted" style="margin-top:6px;line-height:1.5" id="g-sub">${setting
            ? 'Codul (4–8 cifre) protejează configurarea cartelelor și deblochează panoul dacă pierzi cartela.'
            : 'Configurarea rămâne deschisă 10 minute după introducerea codului.'}</div>
          ${padHtml()}
        </div>`;
      const box = $('#c-body', root);
      const pad = bindPad(box, setting ? 'cod nou' : 'cod admin', async (code) => {
        try {
          if (setting) {
            if (first === null) {
              first = code;
              $('#g-sub', root).textContent = 'Confirmă codul introducându-l încă o dată.';
              pad.reset();
              return;
            }
            if (code !== first) { first = null; toast('Codurile nu coincid. Reîncearcă.', 'error'); $('#g-sub', root).textContent = 'Introdu din nou codul nou.'; return; }
            await api.post('/api/access/code/set', { new_code: code });
            toast('Codul de admin a fost setat', 'ok');
          } else {
            await api.post('/api/access/code/verify', { pin: code });
          }
          refresh();
        } catch (e) { toast(e.message, 'error'); }
      });
    }

    // ---------------------------------------------------------- lista de cartele
    function renderCards() {
      const s = state;
      const acc = s?.access || {};
      const cards = (s?.rfid_cards || []).filter((c) => c.source === 'db');
      $('#c-actions', root).innerHTML = `
        <button class="btn ghost" data-a="code">${icon('lock')}Schimbă codul</button>
        <button class="btn primary" data-a="enroll">${icon('plus')}Adaugă cartelă</button>`;
      $('#c-body', root).innerHTML = `<div class="grid-2" style="align-items:start">
        <div class="card">
          <div class="card-head"><h2>Cartele înrolate</h2><span class="chip">${cards.length}</span></div>
          ${cards.length ? cards.map((c) => {
            const lvl = ROLE_LEVEL[c.role] || 'user';
            return `<div class="card-row"><span style="width:18px;height:18px;color:var(--muted)">${icon('fingerprint')}</span>
              <div class="grow"><div class="small strong ellipsis">${esc(c.label)}</div><div class="tiny muted">UID ${esc(c.uid)}</div></div>
              <span class="role-pill ${lvl}">${lvl === 'admin' ? 'Administrator' : 'Utilizator'}</span>
              <button class="icon-btn" data-del="${esc(c.uid)}" data-label="${esc(c.label)}" title="Revocă">${icon('trash')}</button></div>`;
          }).join('') : `<div class="empty-state">${icon('fingerprint')}Nicio cartelă înrolată încă.</div>`}
        </div>
        <div class="stack">
          ${personsHtml()}
          ${acc.setup_mode ? `<div class="notice warn">${icon('alert')}<div>Nu există încă nicio cartelă de <b>administrator</b>, deci panoul este deschis complet. După înrolarea primei cartele de admin, panoul pornește în <b>modul dashboard</b> și se deblochează doar cu cartela sau codul.</div></div>` : ''}
          <div class="card">
            <div class="card-head"><h2>Moduri de acces</h2></div>
            <div class="setting-row"><div class="label"><div class="t">Dashboard (fără cartelă)</div><div class="d">Lumini, temperatură și vizualizarea alertelor</div></div></div>
            <div class="setting-row"><div class="label"><div class="t"><span class="role-pill user">Utilizator</span></div><div class="d">Cartelă de utilizator sau PIN personal: + Climat, Vreme, Notițe, camera live, confirmarea alertelor</div></div></div>
            <div class="setting-row"><div class="label"><div class="t"><span class="role-pill admin">Administrator</span></div><div class="d">Acces complet: setări, calibrare și (cu cod) cartele</div></div></div>
            <div class="setting-row"><div class="label"><div class="t">Blocare automată</div><div class="d">După ${Math.round((acc.idle_timeout_sec || 300) / 60)} min fără activitate</div></div></div>
          </div>
        </div>
      </div>`;
    }

    function enrollModal() {
      let uid = null;
      let role = 'senior';
      openModal(`
        <h3>Adaugă cartelă RFID</h3>
        <div id="en-step"></div>
        <div class="field"><label>Nume</label><input class="input" id="en-label" maxlength="64" placeholder="ex. Maria" /></div>
        <div class="field"><label>Mod de acces</label>${segHtml('role', CARD_ROLES, role, 'full')}</div>
        <div class="foot"><button class="btn ghost" data-a="cancel">Anulează</button><button class="btn primary" data-a="save" disabled>${icon('check')}Înrolează</button></div>`, (m, close) => {
        const paint = () => {
          $('#en-step', m).innerHTML = uid
            ? `<div class="card-row"><span style="width:18px;height:18px;color:var(--green)">${icon('check')}</span><div class="grow"><div class="small strong">Cartelă detectată</div><div class="tiny muted">UID ${esc(uid)}</div></div><button class="btn sm ghost" data-a="rescan">Altă cartelă</button></div>`
            : `<div class="card-row"><div class="rfid-orb" style="width:40px;height:40px;margin:0">${icon('fingerprint')}</div><div class="grow"><div class="small strong">Apropie cartela nouă de cititor…</div><div class="tiny muted">Cartelele deja înrolate nu apar aici.</div></div></div>`;
          m.querySelector('[data-a="save"]').disabled = !uid;
        };
        paint();
        const unsub = live.subscribe((st) => {
          if (!document.body.contains(m)) { unsub(); return; }
          const u = st?.last_unknown_rfid;
          if (u && !uid) { uid = u; paint(); }
        });
        m.addEventListener('click', async (e) => {
          const seg = e.target.closest('[data-seg="role"] button');
          if (seg) {
            role = seg.dataset.v;
            seg.parentElement.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === seg));
            return;
          }
          const a = e.target.closest('[data-a]')?.dataset.a;
          if (a === 'cancel') { unsub(); close(); }
          if (a === 'rescan') { uid = null; paint(); }
          if (a === 'save') {
            const label = $('#en-label', m).value.trim();
            if (!label) { toast('Dă un nume cartelei.', 'error'); return; }
            try {
              await api.post('/api/rfid/add', { uid, label, role });
              unsub();
              close();
              toast(`Cartelă înrolată: ${label}`, 'ok');
            } catch (err) { toast(err.message, 'error'); if (err.status === 403) refresh(); }
          }
        });
      });
    }

    /** Cere un PIN de două ori (introducere + confirmare); onDone(pin) la final. */
    function pinTwice(m, titleSel, titles, onDone) {
      let first = null;
      const pad = bindPad(m, '4–8 cifre', async (code) => {
        if (first === null) { first = code; $(titleSel, m).textContent = titles[1]; pad.reset(); return; }
        if (code !== first) { first = null; $(titleSel, m).textContent = titles[0]; toast('PIN-urile nu coincid. Reîncearcă.', 'error'); return; }
        const ok = await onDone(code);
        if (!ok) { first = null; $(titleSel, m).textContent = titles[0]; }
      });
    }

    function addPersonModal() {
      let role = 'child';
      openModal(`
        <h3>Adaugă persoană (doar PIN)</h3>
        <div class="field"><label>Nume</label><input class="input" id="pp-name" maxlength="40" placeholder="ex. Andrei" /></div>
        <div class="field"><label>Tip</label>${segHtml('prole', PERSON_ROLES, role, 'full')}</div>
        <div class="tiny muted" style="margin-top:-4px">Doar tipul <b>Senior</b> vede pagina Medicamente (doar ale lui). Ceilalți nu au acces la ea.</div>
        <div class="field-label" id="pp-title" style="text-align:center;margin-top:4px">Alege un PIN (4–8 cifre)</div>
        ${padHtml()}
        <div class="foot"><button class="btn ghost" data-a="cancel">Anulează</button></div>`, (m, close) => {
        m.addEventListener('click', (e) => {
          const seg = e.target.closest('[data-seg="prole"] button');
          if (seg) {
            role = seg.dataset.v;
            seg.parentElement.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === seg));
          }
          if (e.target.closest('[data-a="cancel"]')) close();
        });
        pinTwice(m, '#pp-title', ['Alege un PIN (4–8 cifre)', 'Confirmă PIN-ul'], async (pin) => {
          const name = $('#pp-name', m).value.trim();
          if (!name) { toast('Scrie numele persoanei.', 'error'); return false; }
          try {
            await api.post('/api/persons', { name, role, pin });
            close();
            toast(`${name} poate intra acum cu PIN-ul`, 'ok');
            loadPersons();
            return true;
          } catch (err) { toast(err.message, 'error'); if (err.status === 403) { close(); refresh(); } return false; }
        });
      });
    }

    function changePersonPinModal(id, name) {
      openModal(`<h3 id="pc-title">PIN nou pentru ${esc(name)}</h3>${padHtml()}<div class="foot"><button class="btn ghost" data-a="cancel">Anulează</button></div>`, (m, close) => {
        m.querySelector('[data-a="cancel"]').onclick = close;
        pinTwice(m, '#pc-title', [`PIN nou pentru ${name}`, 'Confirmă PIN-ul nou'], async (pin) => {
          try {
            await api.patch(`/api/persons/${id}`, { pin });
            close();
            toast(`PIN schimbat pentru ${name}`, 'ok');
            return true;
          } catch (err) { toast(err.message, 'error'); return false; }
        });
      });
    }

    function changeCodeModal() {
      let step = 0;
      let current = null;
      let next = null;
      const titles = ['Codul curent', 'Codul nou', 'Confirmă codul nou'];
      openModal(`<h3 id="cc-title">${titles[0]}</h3>${padHtml()}<div class="foot"><button class="btn ghost" data-a="cancel">Anulează</button></div>`, (m, close) => {
        m.querySelector('[data-a="cancel"]').onclick = close;
        const pad = bindPad(m, '4–8 cifre', async (code) => {
          if (step === 0) current = code;
          if (step === 1) next = code;
          if (step === 2) {
            if (code !== next) { toast('Codurile nu coincid.', 'error'); step = 1; $('#cc-title', m).textContent = titles[1]; pad.reset(); return; }
            try {
              await api.post('/api/access/code/set', { current_code: current, new_code: next });
              close();
              toast('Codul de admin a fost schimbat', 'ok');
            } catch (e) { toast(e.message, 'error'); close(); }
            return;
          }
          step += 1;
          $('#cc-title', m).textContent = titles[step];
          pad.reset();
        });
      });
    }

    root.addEventListener('click', async (e) => {
      const del = e.target.closest('[data-del]');
      if (del) {
        if (await confirmModal('Revoci cartela?', `„${del.dataset.label}” (UID ${del.dataset.del}) nu va mai debloca panoul.`, 'Revocă', true)) {
          await guard(api.post('/api/rfid/delete', { uid: del.dataset.del }), 'Cartelă revocată').catch(() => refresh());
        }
        return;
      }
      const pdel = e.target.closest('[data-pdel]');
      if (pdel) {
        if (await confirmModal('Ștergi persoana?', `„${pdel.dataset.label}” nu va mai putea intra cu PIN-ul.`, 'Șterge', true)) {
          await guard(api.del(`/api/persons/${pdel.dataset.pdel}`), 'Persoană ștearsă').catch(() => refresh());
          loadPersons();
        }
        return;
      }
      const pedit = e.target.closest('[data-pin-edit]');
      if (pedit) { changePersonPinModal(pedit.dataset.pinEdit, pedit.dataset.label); return; }
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (a === 'person-add') addPersonModal();
      if (a === 'enroll') enrollModal();
      if (a === 'code') changeCodeModal();
    });

    function refresh() {
      const acc = state?.access;
      if (!acc) return;
      // Pagina cere mereu un cod setat; fără cod, întâi se setează unul.
      const want = acc.code_configured && acc.rfid_config_open ? 'cards' : 'gate';
      if (want === 'gate' && (view !== 'gate' || gateFor !== acc.code_configured)) { renderGate(acc); gateFor = acc.code_configured; }
      if (want === 'cards' && (view !== 'cards' || personsFor !== acc.persons_count)) {
        personsFor = acc.persons_count;
        view = want;
        loadPersons();
      }
      if (want === 'cards') renderCards();
      view = want;
    }

    // Închide configurarea la ieșirea din pagină (codul trebuie reintrodus data viitoare).
    return {
      update(s) {
        state = s;
        refresh();
      },
      destroy() { api.post('/api/access/code/close').catch(() => {}); },
    };
  },
};
