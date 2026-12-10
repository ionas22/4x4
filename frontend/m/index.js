// Lansatorul aplicației de telefon: trimite telefonul asociat la modul lui (normal / accesibil).
const box = document.getElementById('box');

function show(html) { box.innerHTML = html; }

async function start() {
  let res;
  try {
    res = await fetch('/api/device/self', { cache: 'no-store' });
  } catch {
    show('<h2>Nu găsesc panoul</h2><p>Verifică dacă telefonul este pe Wi-Fi-ul de acasă, apoi reîncearcă.</p><button class="btn" onclick="location.reload()">Reîncearcă</button>');
    return;
  }
  if (res.status === 401) {
    show(`<h2>Telefonul nu este asociat</h2>
      <ol>
        <li>Pe panoul din casă intră ca administrator.</li>
        <li>Deschide <b>Setări → Telefoane → Asociază</b>.</li>
        <li>Scanează codul QR cu camera acestui telefon.</li>
      </ol>
      <p>Pentru o persoană nevăzătoare, asocierea o face o dată cineva din familie; după aceea aplicația se folosește cu butoane mari, iar răspunsurile sunt citite cu voce.</p>`);
    return;
  }
  if (!res.ok) { show(`<h2>Eroare ${res.status}</h2><button class="btn" onclick="location.reload()">Reîncearcă</button>`); return; }
  const { device } = await res.json();
  location.replace(device?.mode === 'accessible' ? '/app/m/accessible.html' : '/app/#/acasa');
}

start();
