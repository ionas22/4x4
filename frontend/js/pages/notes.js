// Notițe & sarcini: listă de lucruri de făcut cu termen și prioritate + notițe libere.
import { api } from '../api.js';
import { icon } from '../icons.js';
import { $, confirmModal, dueLabel, esc, guard, localParts, localToIso, openModal, parseIso, segHtml, toast } from '../ui.js';

const PRIOS = [['low', 'Scăzută'], ['normal', 'Normală'], ['high', 'Urgentă']];
const KINDS = [['todo', 'Sarcină', 'list'], ['note', 'Notiță', 'notes']];
const DAY_NAMES = ['duminică', 'luni', 'marți', 'miercuri', 'joi', 'vineri', 'sâmbătă'];

function dayOptions() {
  const out = [];
  const now = new Date();
  for (let i = 0; i < 15; i++) {
    const d = new Date(now.getTime() + i * 86400000);
    const p = localParts(d);
    const label = i === 0 ? 'Azi' : i === 1 ? 'Mâine' : `${DAY_NAMES[new Date(Date.UTC(p.y, p.m - 1, p.d)).getUTCDay()]} ${p.d}.${String(p.m).padStart(2, '0')}`;
    out.push([p.key, label]);
  }
  return out;
}

export default {
  mount(root) {
    root.innerHTML = `
      <div class="page-head">
        <div><h1>Notițe <em>&amp; de făcut</em></h1><div class="sub">Mementourile scadente apar ca notificări pe panou</div></div>
        <div class="grow"></div>
        <div class="actions">
          <button class="btn" data-new="note">${icon('notes')}Notiță</button>
          <button class="btn primary" data-new="todo">${icon('plus')}Sarcină</button>
        </div>
      </div>
      <div class="page-scroll">
        <div class="grid-2">
          <div class="card">
            <div class="card-head"><h2>De făcut <span class="chip" id="n-open">0</span></h2>
              <button class="btn sm ghost" id="n-show-done">Arată finalizate</button></div>
            <div id="n-todos"></div>
          </div>
          <div class="card">
            <div class="card-head"><h2>Notițe</h2></div>
            <div class="notes-grid" id="n-notes"></div>
          </div>
        </div>
      </div>`;

    let notes = [];
    let showDone = false;

    async function load() {
      try { notes = (await api.get('/api/notes')).notes; } catch (e) { toast(e.message, 'error'); }
      render();
    }

    function render() {
      const todos = notes.filter((n) => n.kind === 'todo' && (showDone || !n.done));
      const free = notes.filter((n) => n.kind === 'note');
      $('#n-open', root).textContent = notes.filter((n) => n.kind === 'todo' && !n.done).length;
      $('#n-show-done', root).textContent = showDone ? 'Ascunde finalizate' : 'Arată finalizate';
      $('#n-todos', root).innerHTML = todos.length ? todos.map((n) => {
        const due = dueLabel(n.due_at);
        return `<div class="todo ${n.done ? 'done' : ''}">
          <button class="check" data-check="${n.id}">${icon('check')}</button>
          <button class="open" data-edit="${n.id}"><div class="tt ellipsis">${esc(n.title)}</div>
            <div class="meta"><span class="prio ${esc(n.priority)}"></span>${n.due_at ? `<span class="due ${n.done ? '' : due.cls}">${esc(due.text)}</span>` : '<span class="tiny muted">Fără termen</span>'}
            ${n.body ? `<span class="tiny muted ellipsis">· ${esc(n.body)}</span>` : ''}</div></button>
        </div>`;
      }).join('') : `<div class="empty-state">${icon('check')}Nimic de făcut. Adaugă o sarcină nouă.</div>`;

      $('#n-notes', root).innerHTML = free.length ? free.map((n) => `
        <button class="note-card ${esc(n.priority)}" data-edit="${n.id}"><div class="tt">${esc(n.title)}</div><div class="bd">${esc(n.body)}</div>
          ${n.due_at ? `<span class="due ${dueLabel(n.due_at).cls}" style="align-self:flex-start;margin-top:auto">${esc(dueLabel(n.due_at).text)}</span>` : ''}</button>`).join('')
        : `<div class="empty-state" style="grid-column:1/-1">${icon('notes')}Nicio notiță încă.</div>`;
    }

    function editor(note, kind) {
      const n = note || { kind, title: '', body: '', priority: 'normal', due_at: null };
      const d = parseIso(n.due_at);
      const lp = localParts(d || new Date(Date.now() + 3600000));
      let hasDue = !!d;
      const days = dayOptions();
      if (d && !days.some(([k]) => k === lp.key)) days.unshift([lp.key, `${lp.d}.${String(lp.m).padStart(2, '0')}.${lp.y}`]);
      const hours = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, '0'));
      const mins = ['00', '15', '30', '45'];
      const curMin = String(Math.round(lp.mm / 15) * 15 % 60).padStart(2, '0');

      openModal(`
        <h3>${note ? 'Editează' : 'Adaugă'} ${n.kind === 'note' ? 'notița' : 'sarcina'}</h3>
        ${segHtml('kind', KINDS, n.kind, 'full')}
        <div class="field"><label>Titlu</label><input class="input" id="e-title" maxlength="120" value="${esc(n.title)}" placeholder="ex. Udă florile" /></div>
        <div class="field"><label>Detalii</label><textarea class="textarea" id="e-body" maxlength="2000" placeholder="Opțional">${esc(n.body)}</textarea></div>
        <div class="field"><label>Prioritate</label>${segHtml('prio', PRIOS, n.priority, 'full')}</div>
        <div class="field"><label>Memento</label>
          <div class="row">
            ${segHtml('due', [['0', 'Fără'], ['1', 'Cu termen']], hasDue ? '1' : '0')}
            <span class="row ${hasDue ? '' : 'hidden'}" id="e-due" style="gap:4px">
              <span class="select-wrap"><select id="e-day">${days.map(([k, l]) => `<option value="${k}" ${k === lp.key ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>${icon('chevronDown')}</span>
              <span class="select-wrap"><select id="e-h">${hours.map((h) => `<option ${+h === lp.hh ? 'selected' : ''}>${h}</option>`).join('')}</select>${icon('chevronDown')}</span>
              <span class="muted">:</span>
              <span class="select-wrap"><select id="e-m">${mins.map((m) => `<option ${m === curMin ? 'selected' : ''}>${m}</option>`).join('')}</select>${icon('chevronDown')}</span>
            </span>
          </div>
        </div>
        <div class="foot">
          ${note ? `<button class="btn danger left" data-a="del">${icon('trash')}Șterge</button>` : ''}
          <button class="btn ghost" data-a="cancel">Anulează</button>
          <button class="btn primary" data-a="save">${icon('check')}Salvează</button>
        </div>`, (m, close) => {
        let k = n.kind;
        let prio = n.priority;
        m.addEventListener('click', async (e) => {
          const seg = e.target.closest('[data-seg] button');
          if (seg) {
            const box = seg.parentElement;
            box.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === seg));
            if (box.dataset.seg === 'kind') k = seg.dataset.v;
            if (box.dataset.seg === 'prio') prio = seg.dataset.v;
            if (box.dataset.seg === 'due') { hasDue = seg.dataset.v === '1'; $('#e-due', m).classList.toggle('hidden', !hasDue); }
            return;
          }
          const a = e.target.closest('[data-a]')?.dataset.a;
          if (a === 'cancel') close();
          if (a === 'del') {
            close();
            if (await confirmModal('Ștergi?', `„${n.title}” va fi șters definitiv.`, 'Șterge', true)) {
              await guard(api.del(`/api/notes/${note.id}`), 'Șters');
              load();
            }
          }
          if (a === 'save') {
            const title = $('#e-title', m).value.trim();
            if (!title) { toast('Titlul este obligatoriu.', 'error'); $('#e-title', m).focus(); return; }
            let dueIso = null;
            if (hasDue) {
              const [y, mo, d2] = $('#e-day', m).value.split('-').map(Number);
              dueIso = localToIso(y, mo, d2, +$('#e-h', m).value, +$('#e-m', m).value);
            }
            const body = { kind: k, title, body: $('#e-body', m).value.trim(), priority: prio };
            try {
              if (note) {
                await api.patch(`/api/notes/${note.id}`, dueIso ? { ...body, due_at: dueIso } : { ...body, clear_due: true });
              } else {
                await api.post('/api/notes', { ...body, due_at: dueIso });
              }
              close();
              toast('Salvat', 'ok', 2000);
              load();
            } catch (err) { toast(err.message, 'error'); }
          }
        });
        if (!note) setTimeout(() => $('#e-title', m).focus(), 60);
      });
    }

    root.addEventListener('click', async (e) => {
      const nw = e.target.closest('[data-new]');
      if (nw) return editor(null, nw.dataset.new);
      const ed = e.target.closest('[data-edit]');
      if (ed) return editor(notes.find((n) => n.id === +ed.dataset.edit));
      const ck = e.target.closest('[data-check]');
      if (ck) {
        const n = notes.find((x) => x.id === +ck.dataset.check);
        await guard(api.patch(`/api/notes/${n.id}`, { done: !n.done }));
        load();
      }
    });
    $('#n-show-done', root).onclick = () => { showDone = !showDone; render(); };

    load();
    let lastSig = '';
    return {
      update(s) {
        // Reîncarcă lista când alt ecran/dispozitiv a modificat notițele.
        const n = s.home?.notes;
        const sig = n ? `${n.open_todos}/${n.done_todos}/${n.notes_count}/${(n.upcoming || []).map((u) => u.updated_at).join()}` : '';
        if (sig !== lastSig) { if (lastSig) load(); lastSig = sig; }
      },
    };
  },
};
