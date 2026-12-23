#!/usr/bin/env bash
# Installer for uConsole ADS-B Radar
# Repository: https://github.com/MajorFinding/uconsole-adsb-radar
# Tested for Parrot Security OS 7.5 ("echo", LXQt/X11, ARM64) & Debian 13 ("trixie", ARM64)
# Installs into ~/.local by default (no root required).
# Options:
#   ./install.sh                 User install (~/.local/bin + LXQt menu entry)
#   ./install.sh --system        System-wide install (/usr/local/bin, uses sudo)
#   ./install.sh --uninstall     Remove user installation
#   ./install.sh --system --uninstall  Remove system-wide installation

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_SCRIPT="uconsole_adsb_radar.py"
DESKTOP_FILE="uconsole-adsb-radar.desktop"
BIN_NAME="uconsole-adsb-radar"

SYSTEM_MODE=false
UNINSTALL_MODE=false
for arg in "$@"; do
  case "${arg}" in
    --system) SYSTEM_MODE=true ;;
    --uninstall) UNINSTALL_MODE=true ;;
    -h|--help)
      echo "Usage: $0 [--system] [--uninstall]"
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      exit 1
      ;;
  esac
done

if [[ "${SYSTEM_MODE}" == true ]]; then
  BIN_DIR="/usr/local/bin"
  APP_DIR="/usr/local/share/applications"
  ICON_DIR="/usr/local/share/icons/hicolor/scalable/apps"
  SUDO="sudo"
else
  BIN_DIR="${HOME}/.local/bin"
  APP_DIR="${HOME}/.local/share/applications"
  ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
  SUDO=""
fi

if [[ "${UNINSTALL_MODE}" == true ]]; then
  echo "==> Uninstalling uConsole ADS-B Radar (${BIN_DIR})..."
  ${SUDO} rm -f "${BIN_DIR}/${BIN_NAME}"
  ${SUDO} rm -f "${APP_DIR}/${DESKTOP_FILE}"
  ${SUDO} rm -f "${ICON_DIR}/uconsole-adsb-radar.svg"
  if command -v update-desktop-database >/dev/null 2>&1; then
    ${SUDO} update-desktop-database "${APP_DIR}" 2>/dev/null || true
  fi
  echo "==> Uninstalled. User config kept at ~/.config/uconsole-adsb-radar/config.json"
  exit 0
fi

echo "==> uConsole ADS-B Radar Installer"

if [[ ! -f "${SCRIPT_DIR}/${APP_SCRIPT}" ]]; then
  echo "Error: ${APP_SCRIPT} not found in ${SCRIPT_DIR}." >&2
  exit 1
fi

# 1. Verify standard APT dependencies (no pip / no --break-system-packages)
MISSING_PKGS=()
python3 -c "import PyQt6" 2>/dev/null || MISSING_PKGS+=("python3-pyqt6")
python3 -c "import requests" 2>/dev/null || MISSING_PKGS+=("python3-requests")

if (( ${#MISSING_PKGS[@]} > 0 )); then
  echo "Missing standard APT packages: ${MISSING_PKGS[*]}"
  echo "Install with:"
  echo "  sudo apt update && sudo apt install -y ${MISSING_PKGS[*]}"
  read -r -p "Install now via sudo apt? [y/N] " REPLY || true
  if [[ "${REPLY:-n}" =~ ^[yYjJ]$ ]]; then
    sudo apt update
    sudo apt install -y "${MISSING_PKGS[@]}"
  else
    echo "Installation aborted. Please install the required APT packages first."
    exit 1
  fi
fi

# 2. Create target directories
${SUDO} mkdir -p "${BIN_DIR}" "${APP_DIR}" "${ICON_DIR}"

# 3. Install executable & SVG icon
${SUDO} install -m 0755 "${SCRIPT_DIR}/${APP_SCRIPT}" "${BIN_DIR}/${BIN_NAME}"

cat <<'EOF' | ${SUDO} tee "${ICON_DIR}/uconsole-adsb-radar.svg" >/dev/null
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="12" fill="#061008"/>
  <circle cx="32" cy="32" r="24" fill="none" stroke="#4ADE80" stroke-width="2"/>
  <circle cx="32" cy="32" r="15" fill="none" stroke="#276437" stroke-width="1.5"/>
  <circle cx="32" cy="32" r="6" fill="none" stroke="#276437" stroke-width="1.5"/>
  <line x1="32" y1="8" x2="32" y2="56" stroke="#193B22" stroke-width="1"/>
  <line x1="8" y1="32" x2="56" y2="32" stroke="#193B22" stroke-width="1"/>
  <line x1="32" y1="32" x2="49" y2="15" stroke="#4ADE80" stroke-width="2"/>
  <polygon points="44,24 49,32 44,29 39,32" fill="#FACC15"/>
</svg>
EOF

# 4. Install LXQt/Freedesktop menu entry with absolute Exec path
sed "s|^Exec=.*|Exec=${BIN_DIR}/${BIN_NAME}|" "${SCRIPT_DIR}/${DESKTOP_FILE}" \
  | ${SUDO} tee "${APP_DIR}/${DESKTOP_FILE}" >/dev/null

if command -v update-desktop-database >/dev/null 2>&1; then
  ${SUDO} update-desktop-database "${APP_DIR}" 2>/dev/null || true
fi

echo "==> Installation complete!"
echo "    Binary: ${BIN_DIR}/${BIN_NAME}"
echo "    Menu:   ${APP_DIR}/${DESKTOP_FILE}"
if [[ "${SYSTEM_MODE}" == false && ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
  echo "Note: ${BIN_DIR} is not yet in PATH. Launch from the LXQt menu or run:"
  echo "  ${BIN_DIR}/${BIN_NAME}"
else
  echo "Run with: ${BIN_NAME}"
fi
