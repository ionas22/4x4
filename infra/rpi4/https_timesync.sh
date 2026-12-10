#!/usr/bin/env bash
# Sincronizare oră prin HTTPS (antetul `Date`) pentru rețelele care blochează NTP (UDP 123).
# RPi 4 nu are RTC: după repornire ceasul pornește de la ultima oră salvată și rămâne în urmă dacă NTP nu
# răspunde. Scriptul se oprește singur dacă systemd-timesyncd e deja sincronizat.
# Rulează ca root (systemd: https-timesync.service / .timer).
set -euo pipefail

URLS=(https://www.google.com https://www.cloudflare.com https://www.microsoft.com)
MAX_DRIFT_SEC=2

if [[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" == "yes" ]]; then
  echo "NTP sincronizat; nu e nevoie de HTTPS."
  exit 0
fi

fetch_date() {
  # Întâi cu verificare TLS; dacă ceasul e atât de greșit încât certificatul pare invalid, fără verificare
  # (doar pentru a citi ora; nu se trimit date).
  local url="$1" hdr
  hdr="$(curl -sSI --max-time 8 "$url" 2>/dev/null || curl -ksSI --max-time 8 "$url" 2>/dev/null || true)"
  printf '%s\n' "$hdr" | tr -d '\r' | awk 'tolower($1)=="date:"{ $1=""; sub(/^ /,""); print; exit }'
}

for url in "${URLS[@]}"; do
  remote="$(fetch_date "$url")"
  [[ -z "$remote" ]] && continue
  remote_ts="$(date -u -d "$remote" +%s 2>/dev/null)" || continue
  local_ts="$(date -u +%s)"
  drift=$(( remote_ts - local_ts ))
  if (( drift > MAX_DRIFT_SEC || drift < -MAX_DRIFT_SEC )); then
    date -u -s "@${remote_ts}" >/dev/null
    # Salvează ora pentru următoarea pornire (fake-hwclock, dacă există)
    command -v fake-hwclock >/dev/null && fake-hwclock save || true
    echo "Ceas corectat cu ${drift}s după ${url}: $(date)"
  else
    echo "Ceas corect (diferență ${drift}s față de ${url})."
  fi
  exit 0
done

echo "Nu am putut citi ora prin HTTPS (fără internet?)." >&2
exit 1
