#!/usr/bin/env bash
# EdgeGuard - Idempotent Application & Runtime Deploy Script for Raspberry Pi 4 (Bookworm)
# Ruleaza ca root (direct sau apelat din infra/rpi4/install_phase0.sh):
#   sudo bash infra/rpi4/deploy_app.sh
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Eroare: ruleaza acest script cu sudo (root)." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "${SCRIPT_DIR}/../.." && pwd)}"
INSTALL_DIR="${INSTALL_DIR:-/opt/edge_guard}"
DATA_DIR="${DATA_DIR:-/var/lib/edge_guard}"
LINUX_USER="${LINUX_USER:-pi}"

if ! id -u "${LINUX_USER}" >/dev/null 2>&1; then
  echo "Eroare: utilizatorul Linux '${LINUX_USER}' nu exista pe sistem." >&2
  exit 1
fi

# 1. Pachete sistem necesare (instaleaza prin apt doar ce lipseste)
MISSING_APT=()
for pkg in python3-venv python3-picamera2 python3-opencv python3-numpy nftables iw wireplumber; do
  if ! dpkg -s "${pkg}" >/dev/null 2>&1; then
    MISSING_APT+=("${pkg}")
  fi
done

if ! dpkg -s chromium >/dev/null 2>&1 && ! dpkg -s chromium-browser >/dev/null 2>&1; then
  MISSING_APT+=(chromium)
fi

if [[ ${#MISSING_APT[@]} -gt 0 ]]; then
  echo "[deploy] Instalare pachete apt lipsa: ${MISSING_APT[*]}..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y --no-install-recommends "${MISSING_APT[@]}"
else
  echo "[deploy] Pachetele apt necesare (python3-venv, python3-picamera2, python3-opencv, python3-numpy, nftables, iw, wireplumber, chromium) sunt deja instalate."
fi

# 2. Directoare runtime si stocare locala fallback (/var/lib/edge_guard)
install -d -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 \
  "${INSTALL_DIR}" \
  "${INSTALL_DIR}/kiosk" \
  "${INSTALL_DIR}/scripts" \
  "${DATA_DIR}" \
  "${DATA_DIR}/snapshots"

# 3. Mediu virtual Python cu --system-site-packages (pentru python3-picamera2 din apt)
VENV_DIR="${INSTALL_DIR}/venv"
if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  echo "[deploy] Creare venv cu --system-site-packages in ${VENV_DIR}..."
  runuser -u "${LINUX_USER}" -- python3 -m venv --system-site-packages "${VENV_DIR}"
else
  # Asigura ca include-system-site-packages = true daca venv-ul exista deja
  if [[ -f "${VENV_DIR}/pyvenv.cfg" ]] && grep -q '^include-system-site-packages = false' "${VENV_DIR}/pyvenv.cfg"; then
    sed -i 's/^include-system-site-packages = false/include-system-site-packages = true/' "${VENV_DIR}/pyvenv.cfg"
  fi
fi

# 4. Copiere requirements.txt si instalare dependente Python in venv (opencv/numpy vin din apt)
if [[ -f "${REPO_ROOT}/requirements.txt" ]]; then
  install -o "${LINUX_USER}" -g "${LINUX_USER}" -m 644 "${REPO_ROOT}/requirements.txt" "${INSTALL_DIR}/requirements.txt"
else
  echo "Eroare: lipseste ${REPO_ROOT}/requirements.txt." >&2
  exit 1
fi

echo "[deploy] Instalare/actualizare pachete Python din requirements.txt (fara requirements-vision.txt pe RPi)..."
runuser -u "${LINUX_USER}" -- "${VENV_DIR}/bin/pip" install --no-input -r "${INSTALL_DIR}/requirements.txt"

# 5. Copiere cod aplicatie in /opt/edge_guard (owner pi:pi, FARA suprascriere .env)
echo "[deploy] Copiere cod aplicatie in ${INSTALL_DIR} (fara a atinge .env)..."
for app_file in hub.py vision.py profiles.json; do
  if [[ -f "${REPO_ROOT}/${app_file}" ]]; then
    install -o "${LINUX_USER}" -g "${LINUX_USER}" -m 644 "${REPO_ROOT}/${app_file}" "${INSTALL_DIR}/${app_file}"
  else
    echo "Atentie: ${REPO_ROOT}/${app_file} nu a fost gasit." >&2
  fi
done

if [[ -d "${REPO_ROOT}/edgeguard" ]]; then
  install -d -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 "${INSTALL_DIR}/edgeguard"
  cp -a "${REPO_ROOT}/edgeguard/." "${INSTALL_DIR}/edgeguard/"
  rm -rf "${INSTALL_DIR}/edgeguard/__pycache__"
  chown -R "${LINUX_USER}:${LINUX_USER}" "${INSTALL_DIR}/edgeguard"
fi

for exec_file in serial_bridge.py verify_demo.sh sim_node.py; do
  if [[ -f "${REPO_ROOT}/${exec_file}" ]]; then
    install -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 "${REPO_ROOT}/${exec_file}" "${INSTALL_DIR}/${exec_file}"
  fi
done

if [[ -d "${REPO_ROOT}/kiosk" ]]; then
  cp -a "${REPO_ROOT}/kiosk/." "${INSTALL_DIR}/kiosk/"
  chown -R "${LINUX_USER}:${LINUX_USER}" "${INSTALL_DIR}/kiosk"
fi

# Panoul Smart Home multi-pagină (servit de hub la /app/)
if [[ -d "${REPO_ROOT}/frontend" ]]; then
  install -d -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 "${INSTALL_DIR}/frontend"
  rm -rf "${INSTALL_DIR}/frontend/"*
  cp -a "${REPO_ROOT}/frontend/." "${INSTALL_DIR}/frontend/"
  chown -R "${LINUX_USER}:${LINUX_USER}" "${INSTALL_DIR}/frontend"
fi

echo "OK: Deploy aplicatie finalizat in ${INSTALL_DIR} (date locale: ${DATA_DIR})."
