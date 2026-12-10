# EdgeGuard (Raspberry Pi 4 + Arduino Mega 2560)

**EdgeGuard** este o platformă Edge rezilientă offline pentru monitorizarea siguranței rezidențiale și asistență (profiluri `senior`, `child` și `caregiver`). Sistemul combină un nod hardware cu senzori (**Arduino Mega 2560 + OSOYOO MEGA-IoT Shield**: gaz MQ-2, temperatură DHT11, mișcare PIR, cititor RFID RC522, releu 1 canal) și o cameră **Raspberry Pi Camera v2 (CSI)** cu un hub local **FastAPI + SQLite WAL** pe **Raspberry Pi 4**, un **Kiosk touch 7" (800×480)** fără dependențe externe și un worker asincron **Telegram** cu coadă `alert_outbox`.

Toată logica critică (alarme, comandă releu, jurnalizare SQLite, CareLedger RFID și UI kiosk) funcționează **100% local și offline**, într-o rețea Wi-Fi AP izolată de internet (`wlan0`), iar notificările Telegram sunt livrate automat prin `eth0`/`usb0` imediat ce uplink-ul devine disponibil.

---

## Arhitectura sistemului

```mermaid
flowchart LR
    subgraph Node["Nod Hardware (Arduino Mega 2560 + OSOYOO MEGA-IoT)"]
        SENSORS["Senzori: MQ-2, DHT11, PIR, RFID RC522"]
        RELAY["Releu 1 canal (D6)"]
        ESP["ESP-12S Wi-Fi (Serial1)"]
        USB["Plan B: USB Serial (/dev/ttyACM0)"]
    end

    subgraph AP["Rețea AP Izolată pe RPi 4 (wlan0)"]
        WLAN["EdgeGuardAP · 192.168.4.1/24\nip_forward=0 · nftables FORWARD DROP"]
    end

    subgraph RPi["Raspberry Pi 4 (Bookworm 64-bit, Python 3.11, Wayland)"]
        HUB["hub.py (:8000)\nFastAPI · Rule Engine · CareLedger"]
        DB[("SQLite WAL\n/mnt/ssd/events.db\n(fallback /var/lib/edge_guard/)")]
        STATE[("runtime_state.json\n(salvare atomică)")]
        VISION["vision.py (:8001)\nPi Camera v2 CSI · Frame Differencing\nPOST /snapshot (200 JPG)"]
        BRIDGE["serial_bridge.py\n(Plan B USB 115200 baud)"]
        KIOSK["Chromium Kiosk 7&quot; (800×480)\n/app/ · WS /ws"]
        OUTBOX["Worker alert_outbox\n(backoff exponențial + Active Net Probe)"]
    end

    TG["Telegram Bot API\n(prin uplink eth0 / usb0)"]

    SENSORS --> ESP
    ESP -- "POST /api/telemetry\n+ X-API-Key" --> WLAN
    WLAN -- "HTTP 200 {ok, alarm, relay}" --> ESP
    WLAN --> HUB
    ESP --> RELAY

    USB -. "JSON / RELAY:1|0" .-> BRIDGE
    BRIDGE -. "POST 127.0.0.1:8000/api/telemetry" .-> HUB

    VISION -- "POST 127.0.0.1:8000/api/vision\n+ X-API-Key" --> HUB
    HUB -- "POST 127.0.0.1:8001/snapshot\n(async, non-blocant)" --> VISION

    HUB <--> DB
    HUB <--> STATE
    HUB -- "GET / + WS /ws\n(exclusiv 127.0.0.1)" --> KIOSK
    HUB --> OUTBOX
    OUTBOX -- "sendMessage / sendPhoto\n(metadata_only / snapshot_on_critical)" --> TG
```

---

## Componente și structura repository-ului

| Componentă / Fișier | Rol |
| --- | --- |
| [`hub.py`](hub.py) & [`edgeguard/`](edgeguard/api.py) | Backend FastAPI (`:8000`) modularizat în pachetul `edgeguard/` ([`config.py`](edgeguard/config.py), [`models.py`](edgeguard/models.py), [`store.py`](edgeguard/store.py), [`rules.py`](edgeguard/rules.py), [`workers.py`](edgeguard/workers.py), [`api.py`](edgeguard/api.py)) cu `hub.py` ca shim compatibil pentru `uvicorn hub:app`: middleware strict IP + `X-API-Key`, motor de reguli, CareLedger RFID, Watchdog cu stare `stale`, SQLite WAL cu fallback SD, persistență `runtime_state.json`, Active Net Probe și worker Telegram `alert_outbox` cu backoff exponențial. |
| [`vision.py`](vision.py) | Proces separat (`edge-vision.service`): captură CSI 640×360 @ 3–5 FPS prin `picamera2`, detecție mișcare ROI în RAM (frame differencing + debounce), raportare non-blocantă către `POST /api/vision` și micro-server loopback `127.0.0.1:8001/snapshot` (rotație strictă 200 JPG). |
| [`frontend/`](frontend/index.html) & [`edgeguard/home.py`](edgeguard/home.py) | Panoul Smart Home multi-pagină (`/app/`): termostat, confort, vreme Open-Meteo, alerte, notițe/sarcini cu mementouri, istoric senzori. |
| [`edgeguard/access.py`](edgeguard/access.py) & [`edgeguard/meds.py`](edgeguard/meds.py) | Niveluri de acces ale panoului (dashboard / utilizator / admin) deblocate cu RFID, cod de admin sau **PIN personal** pentru persoanele fără cartelă; **medicamentele persoanei vârstnice** (program, mementouri, doze ratate, istoric de aderență). |
| [`edgeguard/rooms.py`](edgeguard/rooms.py) & [`frontend/js/pages/floorplan.js`](frontend/js/pages/floorplan.js) | **Planul casei** interactiv peste fotografia apartamentului ([`frontend/img/house.jpg`](frontend/img/house.jpg), contururile camerelor în `ROOM_LAYOUT`): lumină, climat și jaluzele pe cameră — camera de zi comandă releul D6 și termostatul real, celelalte camere își salvează starea local — plus **robotul de aspirare** (simulat până la integrarea unui robot real). |
| [`frontend/`](frontend/) | Panoul touch 7" multi-pagină servit de `hub.py` la `/app/` (exclusiv `127.0.0.1`); `GET /` redirecționează aici. |
| [`profiles.json`](profiles.json) | Configurația versionată pentru profilurile `senior`, `child`, `caregiver`, maparea cardurilor RFID, politica de notificări/outbox și multiplicatorul Demo Mode. |
| [`node_mega/node_mega.ino`](node_mega/node_mega.ino) | Firmware Arduino Mega 2560 + OSOYOO MEGA-IoT Shield (fără `String`, WiFiEsp DHCP, ISR PIR, MQ-2 warm-up 90s, RC522 1 MHz SPI, DHT11 safe, releu D6 și comutator `USE_SERIAL_FALLBACK`). |
| [`serial_bridge.py`](serial_bridge.py) | Plan B USB Serial Bridge (`/dev/ttyACM0`, 115200 baud, reconectare automată USB) între Mega și `http://127.0.0.1:8000/api/telemetry`, trimițând înapoi `RELAY:1`/`RELAY:0`. |
| [`sim_node.py`](sim_node.py) | Simulator CLI interactiv (Python 3 stdlib, fără dependențe) pentru testarea locală a `hub.py` fără hardware. |
| [`verify_demo.sh`](verify_demo.sh) | Script de audit pre-juriu pe RPi 4 (alimentare `vcgencmd`, stocare writable, NTP, `/health` 200, `/api/acknowledge` 403 pe `eth0`, `ip_forward=0` + `nftables`). |
| [`contracts/api_contract.json`](contracts/api_contract.json) | Contract JSON Schema (Draft 2020-12) pentru `/api/telemetry`, `/api/vision` și WebSocket `/ws`. |
| [`contracts/mega_pinout.json`](contracts/mega_pinout.json) | Harta verificată de pini Arduino Mega 2560 + OSOYOO MEGA-IoT Shield (zero conflicte de magistrală). |
| [`infra/rpi4/install_phase0.sh`](infra/rpi4/install_phase0.sh) | Instalator complet idempotent pe RPi 4: validează `AP_PASS`, apelează deploy-ul aplicației, configurează AP izolat, systemd și autostart kiosk Wayland (`labwc` + fallback `wayfire.ini`). |
| [`infra/rpi4/deploy_app.sh`](infra/rpi4/deploy_app.sh) | Script de deploy idempotent: instalează pachetele apt necesare, creează `/opt/edge_guard/venv --system-site-packages`, instalează `requirements*.txt` și copiază aplicația, `verify_demo.sh`, `sim_node.py` + `frontend/`. |
| [`infra/rpi4/setup_ap_nmcli.sh`](infra/rpi4/setup_ap_nmcli.sh) & [`infra/rpi4/99-isolate-wlan0`](infra/rpi4/99-isolate-wlan0) | Configurare Access Point WPA2-AES (`192.168.4.1/24`, fără parolă implicită) și dispatcher NetworkManager pentru `ip_forward=0` + `nftables FORWARD DROP` pe `wlan0`. |
| [`infra/rpi4/start_kiosk.sh`](infra/rpi4/start_kiosk.sh) & [`infra/rpi4/fstab_ssd.example`](infra/rpi4/fstab_ssd.example) | Wrapper Chromium `--kiosk` nativ pe Wayland cu așteptare `/health`, curățare `Singleton*` și configurare audio PipeWire (`wpctl`), plus exemplu opțional `/etc/fstab` pentru Micro SSD (`/mnt/ssd`). |
| [`infra/rpi4/systemd/edge-core.service`](infra/rpi4/systemd/edge-core.service), [`edge-vision.service`](infra/rpi4/systemd/edge-vision.service), [`edge-serial-bridge.service`](infra/rpi4/systemd/edge-serial-bridge.service), [`wlan0-powersave.service`](infra/rpi4/systemd/wlan0-powersave.service) | Unități systemd least-privilege (`hub.py` cu `EDGE_HOST`/`EDGE_PORT`, `vision.py`, Plan B USB `serial_bridge.py` dezactivat implicit și `wlan0-powersave.service`). |
| [`.env.example`](.env.example), [`requirements.txt`](requirements.txt), [`requirements-vision.txt`](requirements-vision.txt), [`requirements-dev.txt`](requirements-dev.txt) | Template variabile de mediu și liste fixate de dependențe Python 3.11 (hub, vision, teste). |
| [`tests/`](tests/conftest.py) & [`.github/workflows/ci.yml`](.github/workflows/ci.yml) | Suită `pytest` fără hardware ([`test_access.py`](tests/test_access.py), [`test_validation.py`](tests/test_validation.py), [`test_rule_engine.py`](tests/test_rule_engine.py), [`test_security.py`](tests/test_security.py), [`test_workers_and_state.py`](tests/test_workers_and_state.py), [`test_serial_and_vision.py`](tests/test_serial_and_vision.py), [`test_panel_access.py`](tests/test_panel_access.py), [`test_persons_and_meds.py`](tests/test_persons_and_meds.py), [`test_mobile_app.py`](tests/test_mobile_app.py)) și pipeline CI GitHub Actions (Python 3.11 + Node 20). |
| [`index.html`](index.html), [`src/App.tsx`](src/App.tsx), [`src/infraGenerator.ts`](src/infraGenerator.ts) | Consola web React/Vite de configurare Faza 0–5, preview kiosk 1:1 și generator de artefacte exportabile (separată de [`kiosk/index.html`](kiosk/index.html)). |

---

## Matricea de acces pe rute (`hub.py`)

Middleware-ul HTTP din [`hub.py`](hub.py) inspectează direct IP-ul conexiunii TCP (`request.client.host`, fără încredere în `X-Forwarded-For`) și compară `X-API-Key` în timp constant (`hmac.compare_digest`):

| Rută | IP sursă permis | Autentificare | Comportament la respingere | Scop |
| --- | --- | --- | --- | --- |
| `GET /` | `127.0.0.1`, `::1` | Doar loopback | `HTTP 403` | Servește `kiosk/index.html` (override prin `EDGE_INDEX_HTML`; `index.html` din rădăcina Vite este blocat permanent). |
| `WS /ws` | `127.0.0.1`, `::1` | Doar loopback | Close `1008` | Stream live WebSocket (`state_snapshot` / `state_update`) către interfața Kiosk. |
| `POST /api/acknowledge` | `127.0.0.1`, `::1` | Doar loopback | `HTTP 403` | Oprește alarma activă și releul; în Demo Mode resetează cooldown-urile regulilor. |
| `POST /api/profile` | `127.0.0.1`, `::1` | Doar loopback | `HTTP 403` | Schimbă profilul activ (`senior` / `child` / `caregiver`) și salvează atomic în `runtime_state.json`. |
| `POST /api/demo_mode` | `127.0.0.1`, `::1` | Doar loopback | `HTTP 403` | Activează/dezactivează Demo Mode (inactivitate 15s, watchdog 12s) și salvează în `runtime_state.json`. |
| `POST /api/policy` | `127.0.0.1`, `::1` | Doar loopback | `HTTP 403` | Actualizează `telegram_enabled` și `alert_media_policy` (`metadata_only` / `snapshot_on_critical`). |
| `POST /api/calibrate_mq` | `127.0.0.1`, `::1` | Doar loopback | `HTTP 403` | Calibrează pragul MQ-2 la `min(1023, gas_raw + 150)` per profil și persistă în `runtime_state.json`. |
| `POST /api/telemetry` | `192.168.4.0/24`, `127.0.0.1`, `::1` | Header `X-API-Key` | `HTTP 403` (IP) / `HTTP 401` (cheie) | Primește telemetria Arduino Mega / `serial_bridge.py` / `sim_node.py`; întoarce `{"ok": true, "alarm": bool, "relay": bool}`. |
| `POST /api/vision` | `127.0.0.1`, `::1` | Header `X-API-Key` | `HTTP 403` (IP) / `HTTP 401` (cheie) | Primește starea ROI de la `vision.py` și evaluează regula `vision_roi_alert`. |
| `GET /app/…` | `127.0.0.1`, `::1` | Doar loopback | `HTTP 403` | Panoul Smart Home multi-pagină ([`frontend/`](frontend/index.html)), servit cu `Cache-Control: no-cache`. |
| `PATCH /api/home/rooms/{id}`, `POST /api/home/vacuum` | `127.0.0.1`, `::1` | Doar loopback, nivel dashboard | `HTTP 403` | Lumină/climat/jaluzele pentru o cameră din plan; comenzi robot de aspirare (`start` pe camere, `pause`, `resume`, `dock`, `mode`). |
| `/api/home/*`, `/api/notes*` | `127.0.0.1`, `::1` | Doar loopback (prefix) | `HTTP 403` | Setări termostat/confort/vreme, istoric senzori, evenimente filtrate, geocodare și CRUD notițe/sarcini. |
| `GET /health` | Local / interfața de bind | Fără secrete | — | Readiness check pentru `start_kiosk.sh` și `verify_demo.sh` (`ok`, `storage_mode`, `active_profile`, `node_status`, `uplink_online`). |

> Micro-serverul de snapshot din [`vision.py`](vision.py) ascultă exclusiv pe `127.0.0.1:8001` (`POST /snapshot`, `GET /health`).

---

## Limitare cunoscută: detecția `person_present` în `vision.py`

În [`vision.py`](vision.py), clasa `RoiMotionDetector` efectuează **exclusiv detecție de mișcare prin frame differencing adaptiv în ROI** (nu rulează un clasificator ML/deep learning de persoane). Prin urmare:

- Câmpul `person_present` este derivat direct din starea de mișcare debounced (`person_present = motion_in_roi = state_active`).
- Mișcarea non-umană din ROI (animale de companie, perdele, variații bruște de iluminare) poate seta `person_present=true`.
- O persoană complet nemișcată poate ieși treptat din detecție pe măsură ce fundalul adaptiv (`cv2.accumulateWeighted`) o absoarbe.
- Contractul JSON din [`contracts/api_contract.json`](contracts/api_contract.json) păstrează intenționat ambele câmpuri (`person_present` și `motion_in_roi`) neschimbate, astfel încât un detector real de persoane (ex. TFLite / MobileNet-SSD / YOLO) să poată fi integrat ulterior în `vision.py` fără modificări în `hub.py`.

---

## Panoul Smart Home (`/app/`)

Interfața principală a kiosk-ului este un panou de comandă pentru ambianța camerei, fără build și fără CDN (HTML/CSS/JS module în [`frontend/`](frontend/index.html)), proiectat pe o scenă 1000×600 scalată automat (0.8 pe ecranul 7" de 800×480). `start_kiosk.sh` deschide implicit `http://127.0.0.1:8000/app/`; kiosk-ul vechi rămâne la `/`.

**Fluxul datelor de la senzori:**

1. Arduino Mega citește DHT11 (temperatură/umiditate la ≥2.5s), MQ-2 (medie analogică), PIR (ISR) și RFID și trimite JSON la ~2s prin Wi-Fi (`POST /api/telemetry` + `X-API-Key`) sau prin USB → [`serial_bridge.py`](serial_bridge.py).
2. [`edgeguard/rules.py`](edgeguard/rules.py) validează payload-ul (Pydantic), actualizează `hub.sensors`, rulează regulile (gaz cu histerezis, PIR fără RFID, watchdog, inactivitate) și scrie evenimentele în SQLite.
3. După fiecare telemetrie, hub-ul trimite pe `WS /ws` un snapshot complet; acum acesta include și blocul `home` (termostat, confort, vreme compactă, rezumat notițe).
4. [`edgeguard/home.py`](edgeguard/home.py) rulează două bucle: **control** (la 10s: cerere termostat cu histerezis și program eco, alerte de confort cu perioadă de grație de 2 min și cooldown de 30 min, mementouri scadente, eșantion de istoric la 1 min, păstrat 14 zile) și **vreme** (Open-Meteo la 30 min, doar când uplink-ul e online; ultima prognoză e păstrată în SQLite pentru afișare offline).

**Pagini:** Acasă (layout-ul din design: cameră live, istoric senzori, vreme, răsărit/apus, sarcina următoare, cadran termostat, dispozitive), Climat (moduri, ținte confort/eco, histerezis, interval eco, limite de confort, grafic 24h), Vreme (orar 24h, 7 zile, căutare localitate), Alerte (stare alarmă, filtre, confirmare), Notițe (sarcini cu termen și prioritate, notițe libere), Setări (profil, Telegram, mod demo, calibrare MQ-2, fus orar, stare sistem). Câmpurile de text au tastatură pe ecran cu diacritice.

### Acces: cartele RFID, cod de admin și PIN personal

| Cine | Cum intră | Nivel | Medicamente |
| --- | --- | --- | --- |
| Oricine | fără autentificare (mod dashboard) | lumini, temperatură, alerte (citire) | blocat |
| Cartelă de utilizator (`senior`) | RFID | Utilizator: + Climat, Vreme, Notițe, camera live | blocat |
| Persoană fără cartelă, tip **Copil** / **Adult** | PIN personal (4–8 cifre) | Utilizator | blocat |
| Persoană fără cartelă, tip **Senior** | PIN personal | Utilizator | **doar medicamentele ei** |
| Cartelă de admin (`caregiver`/`parent`) sau cod de admin | RFID / PIN | Administrator | toate (adăugare/modificare) |

- Persoanele cu PIN se gestionează din **Setări → Cartele RFID & persoane cu PIN** (necesită administrator + codul de admin). PIN-urile sunt salvate ca hash PBKDF2, trebuie să fie unice și diferite de codul de admin; 5 încercări greșite blochează tastatura 60s.
- Sesiunea se închide automat după `EDGE_PANEL_IDLE_SEC` (implicit 300s) fără activitate.

### Medicamente pentru persoana vârstnică (`/app/#/medicamente`)

- Medicamentele (nume, doză, observații, ore fixe pe zi) aparțin persoanei de tip **Senior** și sunt salvate în SQLite (`medications`, `med_doses`). Le pot adăuga vârstnicul (intrat cu PIN-ul lui) și administratorul.
- La ora programată, bucla de control creează doza și un memento. Pe ecranul comun apare doar un banner generic („E ora medicamentelor pentru …”), fără numele medicamentelor; detaliile se văd după intrarea cu PIN.
- Vârstnicul confirmă cu butonul **„Am luat pastila”** (cu până la 30 min înainte de oră). Doza neconfirmată în 60 min devine **ratată** și apare ca avertisment în Alerte.
- Pagina arată următorul medicament (text mare), lista de azi, aderența pe 7 zile și un istoric pe 30 de zile pe medicament.
- API (loopback, doar vârstnic/admin): `GET /api/meds`, `GET /api/meds/history?days=`, `POST|PUT|DELETE /api/meds/manage[/{id}]`, `POST /api/meds/confirm-now`, `POST /api/meds/doses/{id}/confirm`. Persoane: `GET|POST /api/persons`, `PATCH|DELETE /api/persons/{id}`.

### Aplicația pentru telefon (`http://<ip-pi>:8000/app/m/`)

Telefonul deschide **același panou**, adaptat pentru ecran mic, plus un **mod accesibil** pentru persoane nevăzătoare. Nu e nevoie de componente noi, de certificat sau de microfon: se folosesc ecranul, difuzorul, vibrațiile și camera foto a telefonului. Funcția e **oprită implicit** (`EDGE_MOBILE_ENABLED=false`); cu ea oprită, hub-ul se comportă exact ca înainte (rutele panoului acceptă doar localhost).

| Comandă | Efect |
| --- | --- |
| `sudo bash infra/rpi4/mobile_app.sh on` | instalează codul și permite accesul telefoanelor asociate |
| `sudo bash infra/rpi4/mobile_app.sh off` | oprește accesul telefoanelor; panoul din casă rămâne neschimbat |
| `sudo bash infra/rpi4/mobile_app.sh revert` | reinstalează exact varianta de dinainte (tag `v1-kiosk`); datele se păstrează |
| `bash infra/rpi4/mobile_app.sh status` | arată starea |

- **Asociere fără certificat:** administratorul deschide pe panou *Setări → Telefoane → Asociază* și telefonul scanează codul QR (valabil 5 minute, o singură folosire). Telefonul primește un cookie `HttpOnly`, `SameSite=Strict`, iar hub-ul păstrează doar hash-ul SHA-256 al token-ului. Fără asociere, telefonul vede doar paginile statice; rețeaua izolată a Arduino-ului (`192.168.4.x`) nu are acces. Telefoanele se pot dezasocia oricând.
- **Fără HTTPS:** traficul pe Wi-Fi-ul de acasă nu e criptat de aplicație (PIN-ul, imaginile camerei, cookie-ul). E protejat doar de parola Wi-Fi-ului, deci folosește aplicația doar pe o rețea în care ai încredere.
- **Sesiune proprie pe fiecare telefon:** intrarea cu PIN pe telefon nu deblochează panoul din casă și invers. Regulile rămân aceleași (PIN personal → utilizator, cod de admin → administrator, 5 greșeli → blocare 60 s pe toate ecranele). Ieșirea automată are loc după `EDGE_DEVICE_IDLE_SEC` (implicit 15 min). Modul configurare nu se aplică telefoanelor.
- **Camera live:** pagina *Cameră* (aproximativ 5 cadre/s), doar pentru utilizator/admin, **nu pentru copii**. Pe panoul din casă apare indicatorul „Camera e privită de pe: …”, iar vizualizarea se notează în jurnal.
- **Mod accesibil** (`/app/m/accessible.html`), **fără microfon**: butoane mari pe teme (Casa, Medicamente, Cont). Răspunsurile sunt citite cu voce de telefon (`speechSynthesis`, `ro-RO`) sau de TalkBack/VoiceOver. Acțiuni: rezumat, temperatură, vreme azi/mâine, lumină, termostat ±1°, alarme, cine e la ușă, notițe, medicamentele de azi, „Am luat pastila”, PIN, SOS.
- **„Ce medicament țin în mână?”:** telefonul face o poză codului de bare cu aplicația lui de cameră. Pi-ul citește codul cu OpenCV ([`edgeguard/barcode.py`](edgeguard/barcode.py)), în memorie, fără să salveze poza, și spune ce medicament este și dacă e ora lui. Codul se asociază o dată, din formularul medicamentului („Fă o poză”) sau direct din modul accesibil.
- **SOS:** butonul roșu (apăsare de 2 s, cu 5 s pentru anulare) pornește pe panou o alarmă critică `sos`.
- **Alerte pe telefon:** alertele noi sunt citite cu voce și au vibrații diferite: gaz (lung, continuu), critic, avertisment, medicamente, SOS. Pagina trebuie să fie deschisă; alertele nu ajung cu ecranul stins sau în fundal.
- API nou: `POST /api/devices/pair-code` (admin), `POST /api/pair`, `GET|PATCH|DELETE /api/devices[/{id}]` (admin), `GET|PUT /api/device/self`, `POST /api/sos`, `GET /api/meds/match?code=`, `POST /api/meds/barcode` (corp = poza JPEG).

> Releul D6 este folosit pentru încuietoare. Termostatul calculează cererea de încălzire/răcire (`home.thermostat.demand`), dar până la conectarea unui al doilea releu sau a unei prize smart nu comandă un element fizic.

---

## Instalare pe Raspberry Pi 4

Țintă testată: **Raspberry Pi 4** cu **Raspberry Pi OS 64-bit (Debian Bookworm, Python 3.11, Wayland)**.

### 1. Clonare repository și configurare `/opt/edge_guard/.env`

```bash
git clone <URL_REPO> edgeguard
cd edgeguard
sudo install -d -o pi -g pi -m 755 /opt/edge_guard
sudo install -o pi -g pi -m 600 .env.example /opt/edge_guard/.env
sudo nano /opt/edge_guard/.env
```

Completează obligatoriu în `/opt/edge_guard/.env`:
- `AP_PASS` — parolă WPA2-PSK privată (8–63 caractere; valorile implicite/placeholder sunt respinse înainte de orice modificare de rețea);
- `EDGE_API_KEY` — cheie generată cu `openssl rand -hex 32` (identică cu `EDGE_API_KEY` din [`node_mega/node_mega.ino`](node_mega/node_mega.ino));
- `TELEGRAM_BOT_TOKEN` și `TELEGRAM_CHAT_ID` — necesare pentru livrarea alertelor din `alert_outbox`.

### 2. Provisionare completă (infrastructură + runtime Python + aplicație + Kiosk)

```bash
sudo bash infra/rpi4/install_phase0.sh
```

Scriptul este idempotent și execută automat:
1. Verifică `AP_PASS` din mediu sau `/opt/edge_guard/.env` înainte de a atinge configurația de rețea (dacă `.env` lipsește, îl generează din [`.env.example`](.env.example) și oprește instalarea cu instrucțiuni).
2. Rulează [`infra/rpi4/deploy_app.sh`](infra/rpi4/deploy_app.sh):
   - instalează prin `apt` doar pachetele lipsă (`python3-venv`, `python3-picamera2`, `chromium`);
   - creează `/opt/edge_guard/venv` cu `--system-site-packages` (necesar pentru `python3-picamera2` din apt) și instalează [`requirements.txt`](requirements.txt) + [`requirements-vision.txt`](requirements-vision.txt);
   - copiază `hub.py`, pachetul `edgeguard/`, `vision.py`, `serial_bridge.py`, `verify_demo.sh`, `sim_node.py`, `profiles.json` și `kiosk/` în `/opt/edge_guard` (owner `pi:pi`, fără a suprascrie `.env`);
   - creează `/var/lib/edge_guard` (fallback SQLite, `runtime_state.json`, snapshot-uri) cu owner `pi:pi`.
3. Instalează [`infra/rpi4/99-isolate-wlan0`](infra/rpi4/99-isolate-wlan0) (`ip_forward=0` + `nftables FORWARD DROP` pe `wlan0`) și ridică AP-ul izolat (`192.168.4.1/24`).
4. Instalează și activează unitățile systemd (`wlan0-powersave.service`, `edge-core.service`, `edge-vision.service`) și instalează unitatea opțională `edge-serial-bridge.service` (dezactivată implicit).
5. Instalează `/opt/edge_guard/start_kiosk.sh` și configurează autostart-ul Wayland în `~/.config/labwc/autostart` (plus fallback în `~/.config/wayfire.ini`).

> Pentru actualizarea ulterioară doar a codului aplicației (fără reconfigurarea AP-ului):
> ```bash
> sudo bash infra/rpi4/deploy_app.sh
> sudo systemctl restart edge-core.service edge-vision.service
> ```

### 3. Opțional: montare Micro SSD ext4 în `/mnt/ssd` (`/etc/fstab`)

Dacă folosești un Micro SSD USB pentru stocarea bazei SQLite și a snapshot-urilor (altfel hub-ul face fallback automat pe `/var/lib/edge_guard`), vezi [`infra/rpi4/fstab_ssd.example`](infra/rpi4/fstab_ssd.example):

```bash
sudo blkid /dev/sda1
sudo mkdir -p /mnt/ssd && sudo chown pi:pi /mnt/ssd
# Adaugă în /etc/fstab (înlocuind <UUID_PARTITIE_SSD>):
# UUID=<UUID_PARTITIE_SSD>  /mnt/ssd  ext4  defaults,noatime,nofail,x-systemd.device-timeout=5  0  2
sudo mount -a && mountpoint /mnt/ssd && sudo chown -R pi:pi /mnt/ssd
```

### 4. Pornire servicii

```bash
sudo systemctl restart edge-core.service edge-vision.service
sudo systemctl status wlan0-powersave.service edge-core.service edge-vision.service --no-pager
```

---

## Rulare locală fără hardware (`hub.py` + `sim_node.py`)

Poți rula și testa întregul backend + interfața Kiosk pe orice laptop/PC cu Python 3.11+, fără Raspberry Pi și fără Arduino:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

1. **Pornește hub-ul local** (în terminalul 1):

```bash
export EDGE_API_KEY="dev_local_key_123456"
export EDGE_HOST="127.0.0.1"
export EDGE_PORT="8000"
export EDGE_FALLBACK_DB="./local_events.db"
export EDGE_STATE_PATH="./local_runtime_state.json"
python -m uvicorn hub:app --host 127.0.0.1 --port 8000
```

2. **Deschide interfața Kiosk** în browser la `http://127.0.0.1:8000` (servește automat [`kiosk/index.html`](kiosk/index.html)).

3. **Pornește simulatorul de nod hardware** (în terminalul 2):

```bash
export EDGE_API_KEY="dev_local_key_123456"
python3 sim_node.py --url http://127.0.0.1:8000/api/telemetry
```

Din `sim_node.py` poți trimite heartbeat-uri, vârfuri de gaz MQ-2, declanșări PIR, scanări RFID (`04A1B2C3` părinte, `04D4E5F6` îngrijitor, `04789ABC` senior) sau simula căderea nodului pentru Watchdog.

4. **Rulează suita de teste automate (`pytest`)**:

```bash
pytest -v
```

---

## Configuratorul web React (Vite)

Repository-ul include și o consolă web React/TypeScript (intrarea [`index.html`](index.html) din rădăcină, distinctă de [`kiosk/index.html`](kiosk/index.html)) pentru personalizarea parametrilor Faza 0, exportul scriptului standalone de instalare, inspectarea contractelor/pinout-ului și preview interactiv 1:1 al interfeței kiosk:

```bash
npm install
npm run dev       # pornește serverul local Vite pe http://localhost:3000
npm run lint      # verificare strictă TypeScript (tsc --noEmit)
npm run build     # build de producție în dist/
```

---

## Verificare pre-demo cu `verify_demo.sh`

Înainte de demonstrație / prezentarea în fața juriului pe Raspberry Pi 4, rulează:

```bash
sudo bash verify_demo.sh
```

Scriptul verifică automat următoarele 6 criterii (și iese cu cod nenul dacă vreunul eșuează):
1. `vcgencmd get_throttled == 0x0` (alimentare 5V/3A stabilă, fără undervoltage sau throttling);
2. stocare writable (`/mnt/ssd` sau fallback `/var/lib/edge_guard`);
3. ceas sincronizat NTP prin `timedatectl`;
4. `GET http://127.0.0.1:8000/health` returnează `HTTP 200`;
5. `POST http://<IP_ETH0_OR_USB0>:8000/api/acknowledge` returnează `HTTP 403` (rutele de control sunt blocate din rețea; detectează automat `eth0`, cu fallback pe `usb0` pentru tethering telefon, sau override `ETH_IFACE=...` / `ETH0_IP=...`);
6. `sysctl -n net.ipv4.ip_forward == 0` și regula `nftables` `FORWARD DROP` pentru `wlan0` este activă.

---

## Plan B: USB Serial Fallback (`serial_bridge.py`)

Dacă rețeaua Wi-Fi locală nu poate fi folosită în timpul unei demonstrații, placa Arduino Mega 2560 poate comunica direct prin cablul USB cu Raspberry Pi 4:

1. În [`node_mega/node_mega.ino`](node_mega/node_mega.ino), activează `#define USE_SERIAL_FALLBACK true` și reîncarcă firmware-ul pe Mega 2560.
2. Conectează Arduino Mega la un port USB al Raspberry Pi 4 (`/dev/ttyACM0`).
3. Activează serviciul systemd dedicat [`edge-serial-bridge.service`](infra/rpi4/systemd/edge-serial-bridge.service) (instalat dar dezactivat implicit, astfel încât supraviețuiește reboot-ului pe Plan B):

```bash
sudo systemctl enable --now edge-serial-bridge.service
sudo systemctl status edge-serial-bridge.service --no-pager
```

Pentru oprire / revenire la Wi-Fi AP:
```bash
sudo systemctl disable --now edge-serial-bridge.service
```

Alternativ, poți porni puntea manual în foreground (citește linii JSON la 115200 baud cu reconectare automată USB, face `POST http://127.0.0.1:8000/api/telemetry` cu `X-API-Key` din `.env` și trimite înapoi `RELAY:1\n` sau `RELAY:0\n`):

```bash
/opt/edge_guard/venv/bin/python /opt/edge_guard/serial_bridge.py
```

Parametri opționali prin variabile de mediu (în `/opt/edge_guard/.env` sau shell; se acceptă și aliasurile legacy `SERIAL_PORT`, `SERIAL_BAUD`, `HUB_TELEMETRY_URL`): `EDGE_SERIAL_PORT` (implicit `/dev/ttyACM0`), `EDGE_SERIAL_BAUD` (implicit `115200`), `EDGE_TELEMETRY_URL` (implicit `http://127.0.0.1:8000/api/telemetry`).
