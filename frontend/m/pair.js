// Asocierea telefonului: codul vine din QR (după #) și se folosește o singură dată.
const code = decodeURIComponent(location.hash.slice(1));
// Nu lăsăm codul în istoricul browserului.
history.replaceState(null, '', location.pathname);

const status = document.getElementById('status');
const nameInput = document.getElementById('name');
let mode = 'normal';

const ua = navigator.userAgent;
nameInput.value = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Telefon Android' : 'Telefon';

document.querySelectorAll('[data-mode]').forEach((b) => {
  b.addEventListener('click', () => {
    mode = b.dataset.mode;
    document.querySelectorAll('[data-mode]').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
  });
});

if (!code) {
  status.innerHTML = '<span class="err">Lipsește codul de asociere. Scanează din nou codul QR de pe panou.</span>';
  document.getElementById('go').disabled = true;
}

document.getElementById('form').addEventListener('submit', async (e) => {
  e.preventDefault();
  status.textContent = 'Se asociază…';
  try {
    const res = await fetch('/api/pair', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code, name: nameInput.value.trim() || 'Telefon', mode }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Eroare ${res.status}`);
    status.textContent = 'Telefon asociat. Se deschide aplicația…';
    setTimeout(() => location.replace(mode === 'accessible' ? '/app/m/accessible.html' : '/app/#/acasa'), 600);
  } catch (err) {
    status.innerHTML = `<span class="err">${err.message.replace(/[<&]/g, '')}</span>`;
  }
});
