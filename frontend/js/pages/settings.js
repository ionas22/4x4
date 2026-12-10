// Setări (admin): cartele RFID (protejate de cod), cameră/afișaj, senzor gaz și starea sistemului.
import { api, live } from '../api.js';
import { lockNow } from '../access.js';
import { icon } from '../icons.js';
import { osk } from '../keyboard.js';
import { display, homeSettings } from '../settings-store.js';
import { $, confirmModal, esc, guard, openModal, relTime, selectHtml, switchHtml, toast } from '../ui.js';

const TIMEZONES = ['Europe/Bucharest', 'Europe/Chisinau', 'Europe/London', 'Europe/Berlin', 'Europe/Rome', 'Europe/Madrid', 'UTC'];
const ROLE_LEVEL = { senior: 'user', caregiver: 'admin', parent: 'admin' };

export default {
  mount(root, { navigate }) {
    root.innerHTML = `
      <div class="page-head">
        <div><h1>Setări</h1><div class="sub">Acces, cameră, senzori și starea sistemului EdgeGuard</div></div>
      </div>
      <div class="page-scroll"><div class="grid-2" style="align-items:start">
        <div class="stack">
          <div class="card" id="s-access"></div>
          <div class="card" id="s-phones"></div>
          <div class="card" id="s-room"></div>
        </div>
        <div class="stack">
          <div class="card" id="s-sensors"></div>
          <div class="card" id="s-system"></div>
        </div>
      </div></div>`;

    let state = null;

    function renderAccess() {
      const s = state;
      if (!s) return;
      const acc = s.access || {};
      const cards = (s.rfid_cards || []).filter((c) => c.source === 'db');
      const admins = cards.filter((c) => ROLE_LEVEL[c.role] === 'admin').length;
      $('#s-access', root).innerHTML = `
        <div class="card-head"><h2>Acces &amp; cartele</h2>${acc.session ? `<button class="btn sm" data-a="lock">${icon('lock')}Blochează</button>` : ''}</div>
        <button class="card-row" data-a="cards" style="width:100%;text-align:left">
          <span class="lk" style="width:34px;height:34px;border-radius:10px;display:grid;place-items:center;background:linear-gradient(135deg,var(--orange),var(--pink))"><span style="width:17px;height:17px">${icon('fingerprint')}</span></span>
          <div class="grow"><div class="small strong">Cartele RFID &amp; persoane cu PIN</div>
            <div class="tiny muted">${cards.length} cartele · ${admins} admin · ${acc.persons_count || 0} cu PIN · ${acc.code_configured ? 'protejat cu cod' : 'cod de admin nesetat'}</div></div>
          <span style="width:16px;height:16px;color:var(--muted)">${icon(acc.code_configured ? 'lock' : 'chevronRight')}</span>
        </button>
        ${acc.setup_mode ? `<div class="notice warn" style="margin-top:10px">${icon('alert')}<div>Mod configurare: nu există încă nicio cartelă de administrator, deci panoul este deschis complet.</div></div>` : ''}
        <div class="setting-row" style="margin-top:4px"><div class="label"><div class="t">Mod activ</div><div class="d">${esc(acc.session?.label || '—')} · blocare automată după ${Math.round((acc.idle_timeout_sec || 300) / 60)} min</div></div>
          <span class="role-pill ${acc.level === 'admin' ? 'admin' : 'user'}">${acc.setup_mode ? 'Configurare' : acc.level === 'admin' ? 'Administrator' : 'Utilizator'}</span></div>`;
    }

    // ------------------------------------------------------------ telefoane
    let phones = null;
    let phonesErr = '';
    async function loadPhones() {
      try { phones = await api.get('/api/devices'); phonesErr = ''; } catch (e) { phonesErr = e.message; }
      renderPhones();
    }
    function renderPhones() {
      const el = $('#s-phones', root);
      if (!phones) { el.innerHTML = `<div class="card-head"><h2>Telefoane</h2></div><div class="tiny muted">${esc(phonesErr || 'Se încarcă…')}</div>`; return; }
      const list = phones.devices || [];
      el.innerHTML = `
        <div class="card-head"><h2>${icon('phone', 'style="width:16px;height:16px"')}Telefoane</h2>
          ${phones.mobile_enabled ? `<button class="btn sm primary" data-a="pair">${icon('qr')}Asociază</button>` : ''}</div>
        ${phones.mobile_enabled ? '' : `<div class="notice">${icon('info')}<div>Aplicația pentru telefon este oprită. Se pornește cu <b>EDGE_MOBILE_ENABLED=true</b> în <b>/opt/edge_guard/.env</b> și repornirea serviciului edge-core.</div></div>`}
        ${list.length ? list.map((d) => `<div class="card-row" style="margin-top:6px">
            <span style="width:18px;height:18px;color:var(--muted)">${icon(d.mode === 'accessible' ? 'speaker' : 'phone')}</span>
            <div class="grow"><div class="small strong ellipsis">${esc(d.name)}</div>
              <div class="tiny muted">${d.mode === 'accessible' ? 'Mod accesibil' : 'Mod normal'} · văzut ${esc(d.last_seen_at ? relTime(d.last_seen_at) : 'niciodată')}</div></div>
            <button class="btn sm ghost" data-mode="${d.id}" data-to="${d.mode === 'accessible' ? 'normal' : 'accessible'}">${d.mode === 'accessible' ? 'Normal' : 'Accesibil'}</button>
            <button class="icon-btn" data-revoke="${d.id}" data-label="${esc(d.name)}" title="Dezasociază">${icon('trash')}</button></div>`).join('')
          : `<div class="tiny muted" style="margin-top:4px">Niciun telefon asociat. Pe telefon vezi panoul și camera live; pentru nevăzători există modul accesibil, cu voce.</div>`}`;
    }

    function pairModal() {
      openModal(`<h3>Asociază un telefon</h3><div class="small muted">Se generează codul…</div>`, async (m, close) => {
        let info;
        try { info = await api.post('/api/devices/pair-code'); } catch (e) { toast(e.message, 'error'); close(); return; }
        const until = Date.now() + info.expires_in * 1000;
        m.innerHTML = `
          <h3>Asociază un telefon</h3>
          <div class="col" style="align-items:center;gap:10px">
            <div class="qr-box">${info.qr_svg}</div>
            <div class="small muted" style="line-height:1.5;text-align:center">Scanează codul cu camera telefonului (telefonul trebuie să fie pe Wi-Fi-ul de acasă).<br>Codul expiră în <b id="pq-left">5:00</b> și merge o singură dată.</div>
          </div>
          <div class="tiny muted">Adresa: ${esc(info.base_url)}</div>
          <div class="foot"><button class="btn ghost" data-a="close">Închide</button></div>`;
        const timer = setInterval(() => {
          const left = Math.max(0, Math.round((until - Date.now()) / 1000));
          const el = $('#pq-left', m);
          if (!el) { clearInterval(timer); return; }
          el.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
          if (!left) { clearInterval(timer); el.textContent = 'expirat'; }
        }, 1000);
        const startMax = (state?.events || []).reduce((mx, e) => Math.max(mx, e.id), 0);
        const unsub = live.subscribe((st) => {
          if (!document.body.contains(m)) { unsub(); clearInterval(timer); return; }
          const paired = (st?.events || []).find((e) => e.id > startMax && e.rule === 'device_paired');
          if (paired) { unsub(); clearInterval(timer); close(); toast(paired.message, 'ok'); loadPhones(); }
        });
        m.addEventListener('click', (e) => { if (e.target.closest('[data-a="close"]')) { unsub(); clearInterval(timer); close(); } });
      });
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
          <button data-a="osk">${switchHtml(osk.enabled, 'dark')}</button></div>
        <div class="setting-row"><div class="label"><div class="t">Temă</div><div class="d">Automat: luminoasă între răsărit și apus, întunecată noaptea</div></div>
          <div class="seg">${[['auto', 'Automat'], ['day', 'Zi'], ['night', 'Noapte']].map(([id, l]) => `<button data-set-theme="${id}" class="${display.theme === id ? 'active' : ''}">${l}</button>`).join('')}</div></div>
        <div class="setting-row"><div class="label"><div class="t">Efecte de sticlă reduse</div><div class="d">Fără blur în spatele cardurilor — mai fluid pe Raspberry Pi</div></div>
          <button data-a="lowfx">${switchHtml(display.lowfx, 'dark')}</button></div>`;
    }

    function renderSensors() {
      const s = state;
      if (!s) return;
      $('#s-sensors', root).innerHTML = `
        <div class="card-head"><h2>Senzori</h2></div>
        <div class="setting-row"><div class="label"><div class="t">Calibrare senzor gaz (MQ-2)</div><div class="d">Prag curent: ${s.gas_threshold} · citire ${s.sensors?.gas_raw ?? '—'}</div></div>
          <button class="btn sm" data-a="calibrate">${icon('gas')}Calibrează</button></div>`;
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
        ${row('camera', 'Cameră', s.sensors?.vision?.timestamp ? `ultim cadru ${relTime(s.sensors.vision.timestamp)}` : 'fără date', !!s.sensors?.vision?.timestamp)}`;
    }

    root.addEventListener('click', async (e) => {
      const th = e.target.closest('[data-set-theme]')?.dataset.setTheme;
      if (th) { display.theme = th; renderRoom(); return; }
      try {
        const rv = e.target.closest('[data-revoke]');
        if (rv && await confirmModal('Dezasociezi telefonul?', `„${rv.dataset.label}” nu va mai putea deschide panoul. Pentru a-l folosi din nou trebuie asociat iar.`, 'Dezasociază', true)) {
          await guard(api.del(`/api/devices/${rv.dataset.revoke}`), 'Telefon dezasociat');
          loadPhones();
        }
        const md = e.target.closest('[data-mode]');
        if (md) {
          await guard(api.patch(`/api/devices/${md.dataset.mode}`, { mode: md.dataset.to }), md.dataset.to === 'accessible' ? 'Mod accesibil activat' : 'Mod normal activat');
          loadPhones();
        }
      } catch { /* toast afișat */ }
      const a = e.target.closest('[data-a]')?.dataset.a;
      if (!a || !state) return;
      try {
        if (a === 'cards') navigate('#/cartele');
        if (a === 'lock') lockNow();
        if (a === 'calibrate') {
          if (await confirmModal('Calibrare MQ-2', 'Asigură-te că aerul din cameră este curat. Pragul de alarmă va fi recalculat din citirea curentă.', 'Calibrează')) {
            const r = await guard(api.post('/api/calibrate_mq', {}));
            toast(`Prag nou: ${r.gas_threshold ?? 'actualizat'}`, 'ok');
          }
        }
        if (a === 'room') {
          const name = $('#s-room-name', root).value.trim();
          if (!name) return;
          await guard(homeSettings.save((st) => { st.room_name = name; }), 'Nume salvat');
        }
        if (a === 'osk') { osk.enabled = !osk.enabled; renderRoom(); }
        if (a === 'lowfx') { display.lowfx = !display.lowfx; renderRoom(); }
        if (a === 'pair') pairModal();
      } catch { /* toast afișat */ }
    });
    root.addEventListener('change', async (e) => {
      if (e.target.dataset.name === 'tz') {
        const tz = e.target.value;
        await guard(homeSettings.save((st) => { st.timezone = tz; }), `Fus orar: ${tz}`);
      }
    });

    renderRoom();
    loadPhones();
    return {
      update(s) {
        state = s;
        renderAccess();
        renderSensors();
        renderSystem();
      },
    };
  },
};
