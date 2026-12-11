#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# uninstall_tod_driver.sh
#
# Cleanly removes the installed libfprint-2-tod1-goodixtls511.so plugin from
# /usr/lib/x86_64-linux-gnu/libfprint-2/tod-1/ and restarts fprintd.service.
#
# Logs output to ./uninstall_tod_driver.log (owned by SUDO_USER).
#
# Usage:
#   sudo ./uninstall_tod_driver.sh

set -uo pipefail

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "Please run with sudo: sudo $0" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TOD_DIR="/usr/lib/x86_64-linux-gnu/libfprint-2/tod-1"
DST_SO="${TOD_DIR}/libfprint-2-tod1-goodixtls511.so"
LOG_FILE="${SCRIPT_DIR}/uninstall_tod_driver.log"

cleanup_ownership() {
  if [ -n "${SUDO_UID:-}" ] && [ -n "${SUDO_GID:-}" ] && [ -e "${LOG_FILE}" ]; then
    chown "${SUDO_UID}:${SUDO_GID}" "${LOG_FILE}" || true
  fi
}
trap cleanup_ownership EXIT

{
  echo "=== uninstall_tod_driver.sh started at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="

  if [ -e "${DST_SO}" ]; then
    rm -f "${DST_SO}"
    echo "Removed: ${DST_SO}"
  else
    echo "Not present (already removed): ${DST_SO}"
  fi

  # Remove tod-1 directory only if empty
  if [ -d "${TOD_DIR}" ] && [ -z "$(ls -A "${TOD_DIR}")" ]; then
    rmdir "${TOD_DIR}"
    echo "Removed empty directory: ${TOD_DIR}"
  fi

  echo ""
  echo "=== Restarting fprintd.service ==="
  systemctl restart fprintd
  systemctl status fprintd --no-pager || true

  echo "=== uninstall_tod_driver.sh finished at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
} 2>&1 | tee "${LOG_FILE}"

echo "Log saved to: ${LOG_FILE}"
