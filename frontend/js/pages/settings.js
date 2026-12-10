// Setări: profil, notificări, mod demo, cameră/fus orar, calibrare MQ-2 și starea sistemului.
import { api } from '../api.js';
import { icon } from '../icons.js';
import { osk } from '../keyboard.js';
import { homeSettings } from '../settings-store.js';
import { $, confirmModal, esc, guard, PROFILE_LABELS, relTime, segHtml, selectHtml, switchHtml, toast } from '../ui.js';

const TIMEZONES = ['Europe/Bucharest', 'Europe/Chisinau', 'Europe/London', 'Europe/Berlin', 'Europe/Rome', 'Europe/Madrid', 'UTC'];

export default {
  mount(root) {
    root.innerHTML = `
      <div class="page-head">
        <div><h1>Setări</h1><div class="sub">Profil, notificări, cameră și starea sistemului EdgeGuard</div></div>
      </div>
      <div class="page-scroll"><div class="grid-2" style="align-items:start">
        <div class="stack">
          <div class="card" id="s-general"></div>
          <div class="card" id="s-room"></div>
        </div>
        <div class="stack">
          <div class="card" id="s-system"></div>
        </div>
      </div></div>`;

    let state = null;

    function renderGeneral() {
      const s = state;
      if (!s) return;
      const out = s.outbox || {};
      $('#s-general', root).innerHTML = `
        <div class="card-head"><h2>Siguranță &amp; notificări</h2></div>
        <div class="setting-row"><div class="label"><div class="t">Profil activ</div><div class="d">Pragurile regulilor (gaz, inactivitate, RFID)</div></div></div>
        ${segHtml('profile', Object.entries(PROFILE_LABELS).map(([k, v]) => [k, v]), s.active_profile, 'full')}
        <div class="setting-row" style="margin-top:6px"><div class="label"><div class="t">Notificări Telegram</div><div class="d">${out.pending_count ?? 0} în coadă · ${out.failed_count ?? 0} eșuate</div></div>
          <button data-a="telegram">${switchHtml(out.telegram_enabled, 'dark')}</button></div>
        <div class="setting-row"><div class="label"><div class="t">Imagini în alerte</div><div class="d">Trimite snapshot doar la alerte critice</div></div>
          <button data-a="media">${switchHtml(out.alert_media_policy === 'snapshot_on_critical', 'dark')}</button></div>
        <div class="setting-row"><div class="label"><div class="t">Mod demo</div><div class="d">Praguri și timpi reduși pentru prezentări</div></div>
          <button data-a="demo">${switchHtml(s.demo_mode, 'dark')}</button></div>
        <div class="setting-row"><div class="label"><div class="t">Calibrare senzor gaz</div><div class="d">Prag curent: ${s.gas_threshold} · citire ${s.sensors?.gas_raw ?? '—'}</div></div>
          <button class="btn sm" data-a="calibrate">${icon('gas')}Calibrează</button></div>`;
    }

    async function renderRoom() {
      const st = await homeSettings.load();
      $('#s-room', root).innerHTML = `
        <div class="card-head"><h2>Cameră &amp; afișaj</h2></div>
        <div class="field"><label>Numele camerei</label>
          <div class="row"><input class="input" id="s-room-name" maxlength="40" value="${esc(st.room_name)}" /><button class="btn primary" data-a="room">${icon('check')}</button></div></div>
        <div class="setting-row" style="margin-top:6px"><div class="label"><div class="t">Fus orar</div><div class="d">Folosit de programul eco și mementouri</div></div>
          ${selectHtml('tz', TIMEZONES.map((t) => [t, t]), st.timezone)}</div>
        <div class="setting-row"><div class="label"><div class="t">Tastatură pe ecran</div><div class="d">Pentru ecranul tactil fără tastatură fizică</div></div>
          <button data-a="osk">${switchHtml(osk.enabled, 'dark')}</button></div>`;
    }

    function renderSystem() {
      const s = state;
      if (!s) return;
      const sys = s.system || {};
      const node = sys.node || {};
      const net = sys.network || {};
      const sto = sys.storage || {};
      const row = (ic, t, v, ok) => `<div class="setting-row"><span style="width:18px;height:18px;color:${ok === false ? 'var(--red)' : ok ? 'var(--green)' : 'var(--muted)'}">${icon(ic)}</span>
        <div class="label"><div class="t">${t}</div></div><div class="small muted" style="text-align:right">${v}</div></div>`;
      $('#s-system', root).innerHTML = `
        <div class="card-head"><h2>Sistem</h2><span class="chip">${s.timestamp ? `actualizat ${relTime(s.timestamp)}` : ''}</span></div>
        ${row('chip', 'Nod senzori (Arduino Mega)', `${esc(node.status)} · ${relTime(node.last_seen_at)}`, node.status === 'online')}
        ${row('wifi', 'Rețea AP', `${esc(net.ap_ssid)} · ${net.ap_clients ?? 0} clienți`, true)}
        ${row('cloud', 'Internet (uplink)', net.uplink_online ? 'online' : 'offline', !!net.uplink_online)}
        ${row('shield', 'Izolare wlan0', net.wlan0_isolated === null ? 'necunoscut' : net.wlan0_isolated ? 'activă' : 'INACTIVĂ', net.wlan0_isolated)}
        ${row('database', 'Stocare', `${esc(sto.storage_mode)} · ${sto.db_size_mb ?? 0} MB · ${sto.disk_free_mb ?? 0} MB liber`, true)}
        ${row('camera', 'Cameră', s.sensors?.vision?.timestamp ? `ultim cadru ${relTime(s.sensors.vision.timestamp)}` : 'fără date', !!s.sensors?.vision?.timestamp)}
        ${row('motion', 'Ultima activitate', s.seconds_since_activity != null ? `acum ${Math.round(s.seconds_since_activity / 60)} min` : '—')}`;
    }

    root.addEventListener('click', async (e) => {
      const seg = e.target.closest('[data-seg="profile"] button');
      if (seg) {
        await guard(api.post('/api/profile', { profile: seg.dataset.v }), `Profil: ${PROFILE_LABELS[seg.dataset.v]}`);
        return;
      }
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (!a || !state) return;
      try {
        if (a === 'telegram') await guard(api.post('/api/policy', { telegram_enabled: !state.outbox?.telegram_enabled }));
        if (a === 'media') {
          const next = state.outbox?.alert_media_policy === 'snapshot_on_critical' ? 'metadata_only' : 'snapshot_on_critical';
          await guard(api.post('/api/policy', { alert_media_policy: next }));
        }
        if (a === 'demo') await guard(api.post('/api/demo_mode', { demo_mode: !state.demo_mode }));
        if (a === 'calibrate') {
          if (await confirmModal('Calibrare MQ-2', 'Asigură-te că aerul din cameră este curat. Pragul de alarmă va fi recalculat din citirea curentă.', 'Calibrează')) {
            const r = await guard(api.post('/api/calibrate_mq', {}));
            toast(`Prag nou: ${r.new_threshold ?? r.gas_threshold ?? 'actualizat'}`, 'ok');
          }
        }
        if (a === 'room') {
          const name = $('#s-room-name', root).value.trim();
          if (!name) return;
          await guard(homeSettings.save((st) => { st.room_name = name; }), 'Nume salvat');
        }
        if (a === 'osk') { osk.enabled = !osk.enabled; renderRoom(); }
      } catch { /* toast afișat */ }
    });
    root.addEventListener('change', async (e) => {
      if (e.target.dataset.name === 'tz') {
        const tz = e.target.value;
        await guard(homeSettings.save((st) => { st.timezone = tz; }), `Fus orar: ${tz}`);
      }
    });

    renderRoom();
    return {
      update(s) {
        state = s;
        renderGeneral();
        renderSystem();
      },
    };
  },
};
