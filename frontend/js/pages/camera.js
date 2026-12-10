// Camera live (pe telefon și pe panou): cadre JPEG din hub, cât de repede răspunde camera (~3–5/s).
import { canCamera } from '../access.js';
import { icon } from '../icons.js';
import { $, esc, toast } from '../ui.js';

const MIN_GAP_MS = 200; // cel mult ~5 cadre pe secundă

export default {
  mount(root) {
    root.innerHTML = `
      <div class="page-head">
        <div><h1>Camera <em>live</em></h1><div class="sub">Imagine directă de la camera din casă · nu se înregistrează nimic</div></div>
        <div class="grow"></div>
        <div class="actions">
          <button class="btn ghost sm" id="cam-pause" aria-label="Pauză">${icon('pause')}</button>
          <button class="btn ghost sm" id="cam-full" aria-label="Ecran complet">${icon('expand')}</button>
        </div>
      </div>
      <div class="cam-box" id="cam-box">
        <img id="cam-img" alt="Imagine live de la camera din casă" />
        <div class="live on" id="cam-live"><i></i><span>Se conectează…</span></div>
        <div class="cam-msg hidden" id="cam-msg"></div>
      </div>
      <div class="cam-meta small muted" id="cam-meta"></div>`;

    const img = $('#cam-img', root);
    const live = $('#cam-live', root);
    const msg = $('#cam-msg', root);
    let stopped = false;
    let paused = false;
    let lastUrl = null;
    let frames = 0;
    let since = performance.now();

    const showMsg = (text) => {
      msg.textContent = text;
      msg.classList.toggle('hidden', !text);
    };

    async function loop() {
      while (!stopped) {
        if (paused || document.hidden) { await sleep(500); continue; }
        if (!canCamera()) {
          showMsg('Camera live nu este disponibilă pentru acest profil. Intră cu PIN-ul tău.');
          live.querySelector('span').textContent = 'Blocată';
          live.classList.remove('on');
          await sleep(1500);
          continue;
        }
        const t0 = performance.now();
        try {
          const res = await fetch(`/api/vision/frame?t=${Date.now()}`, { cache: 'no-store' });
          if (!res.ok) throw new Error(res.status === 403 ? 'blocked' : 'offline');
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          await new Promise((ok) => { img.onload = ok; img.onerror = ok; img.src = url; });
          if (lastUrl) URL.revokeObjectURL(lastUrl);
          lastUrl = url;
          frames += 1;
          showMsg('');
          live.classList.add('on');
          const elapsed = (performance.now() - since) / 1000;
          if (elapsed >= 2) {
            live.querySelector('span').textContent = `LIVE · ${(frames / elapsed).toFixed(1)} cadre/s`;
            frames = 0;
            since = performance.now();
          }
          await sleep(Math.max(0, MIN_GAP_MS - (performance.now() - t0)));
        } catch (e) {
          live.classList.remove('on');
          live.querySelector('span').textContent = e.message === 'blocked' ? 'Blocată' : 'Cameră offline';
          showMsg(e.message === 'blocked' ? 'Camera live nu este disponibilă pentru acest profil.' : 'Camera nu răspunde. Reîncerc…');
          await sleep(3000);
        }
      }
    }
    loop();

    $('#cam-pause', root).onclick = (e) => {
      paused = !paused;
      e.currentTarget.innerHTML = icon(paused ? 'skipFwd' : 'pause');
      e.currentTarget.setAttribute('aria-label', paused ? 'Pornește' : 'Pauză');
      toast(paused ? 'Camera e pe pauză' : 'Camera pornită', 'info', 1500);
    };
    $('#cam-full', root).onclick = () => {
      const box = $('#cam-box', root);
      if (document.fullscreenElement) document.exitFullscreen();
      else box.requestFullscreen?.().catch(() => {});
    };

    return {
      update(s) {
        const viewers = s?.camera_viewers || [];
        $('#cam-meta', root).innerHTML = viewers.length
          ? `${icon('eye', 'style="width:14px;height:14px;vertical-align:-2px"')} Privită acum de pe: ${esc(viewers.join(', '))}`
          : '';
      },
      destroy() {
        stopped = true;
        if (lastUrl) URL.revokeObjectURL(lastUrl);
      },
    };
  },
};

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }
