#!/usr/bin/env bash
# EdgeGuard Faza 0 - Idempotent Installer for Raspberry Pi 4 (OS 64-bit Bookworm)
# Ruleaza din directorul infra/rpi4: sudo bash install_phase0.sh
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Eroare: ruleaza acest script cu sudo." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
INSTALL_DIR="/opt/edge_guard"
DATA_DIR="/var/lib/edge_guard"
LINUX_USER="${LINUX_USER:-${SUDO_USER:-pi}}"
ENABLE_SERIAL_BRIDGE="${ENABLE_SERIAL_BRIDGE:-true}"
ENV_FILE="${INSTALL_DIR}/.env"

LEGACY_AP_PASS="EdgeGuard2026!"
PLACEHOLDER_AP_PASS="replace_with_wpa2_passphrase"

read_env_value() {
  local file="$1"
  local key="$2"
  local line=""
  local val=""

  [[ -f "${file}" ]] || return 0
  line="$(grep -E "^[[:space:]]*(export[[:space:]]+)?${key}=" "${file}" | tail -n 1 || true)"
  [[ -n "${line}" ]] || return 0

  val="${line#*=}"
  val="${val%$'\r'}"
  # Elimina spatii de inceput/sfarsit si eventuale ghilimele exterioare
  val="${val#"${val%%[![:space:]]*}"}"
  val="${val%"${val##*[![:space:]]}"}"
  if [[ ${#val} -ge 2 ]]; then
    if [[ "${val:0:1}" == '"' && "${val: -1}" == '"' ]] || [[ "${val:0:1}" == "'" && "${val: -1}" == "'" ]]; then
      val="${val:1:${#val}-2}"
    fi
  fi
  printf '%s' "${val}"
}

configure_wayland_kiosk_autostart() {
  local user_home="$1"
  local kiosk_script="$2"

  [[ -d "${user_home}" ]] || return 0

  # 1. Wayland labwc (implicit pe Raspberry Pi OS Bookworm recent)
  local labwc_dir="${user_home}/.config/labwc"
  local labwc_autostart="${labwc_dir}/autostart"
  install -d -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 "${labwc_dir}"
  if ! grep -Fq "${kiosk_script}" "${labwc_autostart}" 2>/dev/null; then
    printf '%s &\n' "${kiosk_script}" >> "${labwc_autostart}"
  fi
  chown "${LINUX_USER}:${LINUX_USER}" "${labwc_autostart}"
  chmod 755 "${labwc_autostart}"

  # 2. Fallback Wayland wayfire (~pi/.config/wayfire.ini)
  local wf_cfg="${user_home}/.config/wayfire.ini"
  install -d -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 "${user_home}/.config"
  if ! grep -Fq "${kiosk_script}" "${wf_cfg}" 2>/dev/null; then
    if [[ -f "${wf_cfg}" ]] && grep -q '^\[autostart\]' "${wf_cfg}"; then
      local tmp_wf
      tmp_wf="$(mktemp)"
      awk -v line="edgeguard_kiosk = ${kiosk_script}" '
        /^\[autostart\]/ && !inserted { print; print line; inserted=1; next }
        { print }
      ' "${wf_cfg}" > "${tmp_wf}"
      mv "${tmp_wf}" "${wf_cfg}"
    else
      printf '\n[autostart]\nedgeguard_kiosk = %s\n' "${kiosk_script}" >> "${wf_cfg}"
    fi
  fi
  chown "${LINUX_USER}:${LINUX_USER}" "${wf_cfg}"
  chmod 644 "${wf_cfg}"
}

install -d -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 "${INSTALL_DIR}" "${INSTALL_DIR}/kiosk"

# 1. .env.example -> /opt/edge_guard/.env (nu suprascrie daca exista deja)
if [[ ! -f "${ENV_FILE}" && -f "${REPO_ROOT}/.env.example" ]]; then
  install -o "${LINUX_USER}" -g "${LINUX_USER}" -m 600 "${REPO_ROOT}/.env.example" "${ENV_FILE}"
  echo "Creat ${ENV_FILE} (chmod 600) din .env.example."
fi

# 2. Rezolva AP_PASS si AP_SSID din mediu sau din /opt/edge_guard/.env (inainte de orice modificare de retea)
if [[ -z "${AP_PASS:-}" ]]; then
  AP_PASS="$(read_env_value "${ENV_FILE}" "AP_PASS")"
fi
if [[ -z "${AP_SSID:-}" ]]; then
  AP_SSID="$(read_env_value "${ENV_FILE}" "AP_SSID")"
fi

if [[ -z "${AP_PASS}" || "${AP_PASS}" == "${LEGACY_AP_PASS}" || "${AP_PASS}" == "${PLACEHOLDER_AP_PASS}" || ${#AP_PASS} -lt 8 || ${#AP_PASS} -gt 63 ]]; then
  echo "Eroare: AP_PASS lipseste sau este invalida (nu poate fi goala, '${LEGACY_AP_PASS}' sau '${PLACEHOLDER_AP_PASS}'; trebuie sa aiba 8-63 caractere)." >&2
  echo "Instalarea a fost oprita inainte de orice modificare de retea." >&2
  echo "Pasi necesari:" >&2
  echo "  1. Editeaza ${ENV_FILE} si seteaza AP_PASS cu o parola WPA2-PSK privata (8-63 caractere)," >&2
  echo "     sau ruleaza cu variabila in mediu: sudo AP_PASS='ParolaTaSecreta' bash ${SCRIPT_DIR}/install_phase0.sh" >&2
  echo "  2. Ruleaza din nou: sudo bash ${SCRIPT_DIR}/install_phase0.sh" >&2
  exit 1
fi

export AP_PASS
if [[ -n "${AP_SSID:-}" ]]; then
  export AP_SSID
fi

# 3. Deploy runtime Python (--system-site-packages venv), pachete apt si cod aplicatie
REPO_ROOT="${REPO_ROOT}" INSTALL_DIR="${INSTALL_DIR}" DATA_DIR="${DATA_DIR}" LINUX_USER="${LINUX_USER}" \
  bash "${SCRIPT_DIR}/deploy_app.sh"

# 4. Dispatcher NetworkManager pentru izolarea wlan0
install -o root -g root -m 755 "${SCRIPT_DIR}/99-isolate-wlan0" /etc/NetworkManager/dispatcher.d/99-isolate-wlan0

# 5. Configureaza si ridica Wi-Fi AP prin nmcli
bash "${SCRIPT_DIR}/setup_ap_nmcli.sh"

# 6. Unitati systemd (edge-serial-bridge.service activat implicit pentru legatura USB directa Arduino)
install -o root -g root -m 644 "${SCRIPT_DIR}/systemd/wlan0-powersave.service" /etc/systemd/system/wlan0-powersave.service
install -o root -g root -m 644 "${SCRIPT_DIR}/systemd/edge-core.service" /etc/systemd/system/edge-core.service
install -o root -g root -m 644 "${SCRIPT_DIR}/systemd/edge-vision.service" /etc/systemd/system/edge-vision.service
if [[ -f "${SCRIPT_DIR}/systemd/edge-serial-bridge.service" ]]; then
  install -o root -g root -m 644 "${SCRIPT_DIR}/systemd/edge-serial-bridge.service" /etc/systemd/system/edge-serial-bridge.service
fi

for unit in edge-core.service edge-vision.service edge-serial-bridge.service; do
  if [[ -f "/etc/systemd/system/${unit}" ]]; then
    sed -i "s/^User=pi$/User=${LINUX_USER}/; s/^Group=pi$/Group=${LINUX_USER}/" "/etc/systemd/system/${unit}"
  fi
done

systemctl daemon-reload
systemctl enable --now wlan0-powersave.service
# Ceas fără RTC + rețele care blochează NTP: sincronizare oră prin HTTPS (la pornire și la 30 min)
install -o root -g root -m 755 "${SCRIPT_DIR}/https_timesync.sh" /opt/edge_guard/https_timesync.sh
install -o root -g root -m 644 "${SCRIPT_DIR}/systemd/https-timesync.service" /etc/systemd/system/https-timesync.service
install -o root -g root -m 644 "${SCRIPT_DIR}/systemd/https-timesync.timer" /etc/systemd/system/https-timesync.timer
systemctl daemon-reload
systemctl enable --now https-timesync.timer
systemctl enable edge-core.service edge-vision.service
if [[ "${ENABLE_SERIAL_BRIDGE}" == "true" && -f /etc/systemd/system/edge-serial-bridge.service ]]; then
  systemctl enable edge-serial-bridge.service
fi

# 7. Script wrapper Kiosk 7" (800x480, Wayland + wpctl) si autostart labwc + wayfire
install -o "${LINUX_USER}" -g "${LINUX_USER}" -m 755 "${SCRIPT_DIR}/start_kiosk.sh" "${INSTALL_DIR}/start_kiosk.sh"
USER_HOME="$(getent passwd "${LINUX_USER}" | cut -d: -f6 || true)"
USER_HOME="${USER_HOME:-/home/${LINUX_USER}}"
configure_wayland_kiosk_autostart "${USER_HOME}" "${INSTALL_DIR}/start_kiosk.sh"

echo "OK: EdgeGuard instalat complet. Verifica secretele din ${ENV_FILE}, apoi ruleaza:"
if [[ "${ENABLE_SERIAL_BRIDGE}" == "true" ]]; then
  echo "  sudo systemctl restart edge-core.service edge-vision.service edge-serial-bridge.service"
else
  echo "  sudo systemctl restart edge-core.service edge-vision.service"
  echo "Pentru USB Serial Bridge (dezactivat prin ENABLE_SERIAL_BRIDGE=false):"
  echo "  sudo systemctl enable --now edge-serial-bridge.service"
fi

