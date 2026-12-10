#!/usr/bin/env bash
# EdgeGuard — aplicația pentru telefon: pornire, oprire și revenire completă la varianta doar-kiosk.
#
#   sudo bash infra/rpi4/mobile_app.sh on      # instalează codul curent și permite telefoanelor asociate (HTTP, port 8000)
#   sudo bash infra/rpi4/mobile_app.sh off     # oprește aplicația de telefon; panoul din casă merge ca înainte
#   sudo bash infra/rpi4/mobile_app.sh revert  # reinstalează exact varianta de dinainte (tag git v1-kiosk)
#   bash infra/rpi4/mobile_app.sh status
#
# Nu modifică parola utilizatorului pi și nu șterge date: cartelele, persoanele, medicamentele și istoricul rămân.
set -euo pipefail

ACTION="${1:-status}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
INSTALL_DIR="${INSTALL_DIR:-/opt/edge_guard}"
ENV_FILE="${INSTALL_DIR}/.env"
LINUX_USER="${LINUX_USER:-pi}"
REVERT_TAG="${REVERT_TAG:-v1-kiosk}"
UNIT=/etc/systemd/system/edge-core.service
DATA_DIR="${DATA_DIR:-/var/lib/edge_guard}"

need_root() {
  if [[ ${EUID} -ne 0 ]]; then echo "Rulează cu sudo: sudo bash $0 ${ACTION}" >&2; exit 1; fi
}

set_env() {  # set_env CHEIE VALOARE — fără a afișa sau atinge celelalte valori din .env
  local key="$1" value="$2"
  touch "${ENV_FILE}"
  if grep -q "^${key}=" "${ENV_FILE}"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "${ENV_FILE}"
  else
    printf '\n%s=%s\n' "${key}" "${value}" >> "${ENV_FILE}"
  fi
  chown "${LINUX_USER}:${LINUX_USER}" "${ENV_FILE}"
}

cleanup_https_leftovers() {
  # Varianta cu HTTPS/certificat a fost înlocuită: scoatem modulele și certificatele ei, dacă există.
  rm -f -- "${INSTALL_DIR}/edgeguard/tls.py" "${INSTALL_DIR}/edgeguard/serve.py"
  if [[ -d "${DATA_DIR}/tls" ]]; then
    rm -rf -- "${DATA_DIR:?}/tls"
    echo "[mobile] Certificatele vechi (${DATA_DIR}/tls) au fost șterse."
  fi
}

home_ip() {
  hostname -I | tr ' ' '\n' | grep -E '^[0-9.]+$' | grep -v '^192\.168\.4\.' | head -n1
}

restart_core() {
  systemctl daemon-reload
  systemctl restart edge-core.service
  for _ in $(seq 1 40); do
    curl -fs -o /dev/null "http://127.0.0.1:8000/health" && return 0
    sleep 0.5
  done
  echo "Atenție: edge-core nu răspunde încă; vezi: journalctl -u edge-core -n 50" >&2
}

case "${ACTION}" in
  on)
    need_root
    bash "${SCRIPT_DIR}/deploy_app.sh"
    install -m 644 "${SCRIPT_DIR}/systemd/edge-core.service" "${UNIT}"
    cleanup_https_leftovers
    set_env EDGE_MOBILE_ENABLED true
    restart_core
    IP="$(home_ip)"
    echo
    echo "Aplicația pentru telefon este pornită (fără certificat, doar pe Wi-Fi-ul de acasă)."
    echo "  Pe panou: Setări → Telefoane → Asociază, apoi scanează codul QR cu telefonul."
    echo "  Adresa:   http://${IP}:8000/app/m/"
    echo "  Oprire:   sudo bash $0 off      Revenire completă: sudo bash $0 revert"
    ;;
  off)
    need_root
    set_env EDGE_MOBILE_ENABLED false
    restart_core
    echo "Aplicația pentru telefon este oprită: telefoanele nu mai au acces. Panoul din casă funcționează ca înainte."
    ;;
  revert)
    need_root
    TMP="$(mktemp -d /tmp/edgeguard-revert.XXXXXX)"
    trap 'rm -rf -- "${TMP:?}"' EXIT
    chown "${LINUX_USER}:${LINUX_USER}" "${TMP}"
    echo "[revert] Export ${REVERT_TAG} din git (fișierele din ${REPO_ROOT} nu se schimbă)..."
    runuser -u "${LINUX_USER}" -- git -C "${REPO_ROOT}" archive "${REVERT_TAG}" | tar -x -C "${TMP}"
    REPO_ROOT="${TMP}" bash "${TMP}/infra/rpi4/deploy_app.sh"
    # Modulele noi nu sunt folosite de varianta veche; le scoatem ca instalarea să fie identică.
    rm -f -- "${INSTALL_DIR}/edgeguard/devices.py" "${INSTALL_DIR}/edgeguard/barcode.py"
    cleanup_https_leftovers
    install -m 644 "${TMP}/infra/rpi4/systemd/edge-core.service" "${UNIT}"
    set_env EDGE_MOBILE_ENABLED false
    restart_core
    echo "Revenit la ${REVERT_TAG}. Telefoanele asociate nu mai au acces; datele (cartele, persoane, medicamente) sunt păstrate."
    echo "Pentru a reveni la aplicația de telefon: sudo bash $0 on"
    ;;
  status)
    VALUE="$(grep -E '^EDGE_MOBILE_ENABLED=' "${ENV_FILE}" 2>/dev/null | cut -d= -f2 || true)"
    echo "EDGE_MOBILE_ENABLED=${VALUE:-false (nesetat)}"
    echo "edge-core: $(systemctl is-active edge-core.service 2>/dev/null || true)"
    if [[ "${VALUE}" == "true" ]] && [[ -f "${INSTALL_DIR}/edgeguard/devices.py" ]]; then
      echo "Telefoane: permise pe http://$(home_ip):8000/app/m/ (asociere prin QR din Setări → Telefoane)"
    else
      echo "Telefoane: oprit (doar panoul din casă)"
    fi
    ;;
  *)
    echo "Folosire: sudo bash $0 on|off|revert|status" >&2
    exit 2
    ;;
esac
