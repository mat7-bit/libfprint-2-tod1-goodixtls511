#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# install_tod_driver.sh
#
# Installs the locally compiled libfprint-2-tod1-goodixtls511.so plugin into
# the system TOD driver directory, restarts fprintd, and verifies detection.
#
# Note on udev/hwdb:
#   /usr/lib/udev/hwdb.d/60-autosuspend-libfprint-2.hwdb already defines
#   usb:v27C6p5110* with ID_AUTOSUSPEND=1 and ID_PERSIST=0 (which cleanly
#   re-enumerates the sensor after S3/S0ix sleep instead of keeping stale
#   MCU/TLS state), so no extra udev/hwdb override is installed.
#
# Logs output to ./install_tod_driver.log (owned by SUDO_USER).
#
# Usage:
#   sudo ./install_tod_driver.sh

set -uo pipefail

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "Please run with sudo: sudo $0" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SRC_SO="${SCRIPT_DIR}/tod-goodixtls511/libfprint-2-tod1-goodixtls511.so"
TOD_DIR="/usr/lib/x86_64-linux-gnu/libfprint-2/tod-1"
DST_SO="${TOD_DIR}/libfprint-2-tod1-goodixtls511.so"
LOG_FILE="${SCRIPT_DIR}/install_tod_driver.log"
TARGET_USER="${SUDO_USER:-root}"

cleanup_ownership() {
  if [ -n "${SUDO_UID:-}" ] && [ -n "${SUDO_GID:-}" ] && [ -e "${LOG_FILE}" ]; then
    chown "${SUDO_UID}:${SUDO_GID}" "${LOG_FILE}" || true
  fi
}
trap cleanup_ownership EXIT

if [ ! -f "${SRC_SO}" ]; then
  echo "Error: built driver not found at ${SRC_SO}" >&2
  exit 1
fi

{
  echo "=== install_tod_driver.sh started at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
  echo "Source:      ${SRC_SO}"
  echo "Destination: ${DST_SO}"

  install -d -m 0755 -o root -g root "${TOD_DIR}"
  install -m 0755 -o root -g root "${SRC_SO}" "${DST_SO}"
  ls -la "${DST_SO}"

  echo ""
  echo "=== Restarting fprintd.service ==="
  systemctl restart fprintd
  systemctl status fprintd --no-pager || true

  echo ""
  echo "=== Checking fprintd-list (${TARGET_USER}) ==="
  if command -v fprintd-list >/dev/null 2>&1; then
    fprintd-list "${TARGET_USER}" 2>&1 || true
  else
    echo "[fprintd-list not installed]"
  fi

  echo "=== install_tod_driver.sh finished at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
} 2>&1 | tee "${LOG_FILE}"

echo "Log saved to: ${LOG_FILE}"
