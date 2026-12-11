#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# rebuild_tod_driver.sh
#
# Cleanly rebuilds the standalone goodixtls511 libfprint-2-tod1 plugin and test
# binaries in ./tod-goodixtls511/, verifies exported symbols, runtime symbol
# resolution, and dynamic FP_TOD_DRIVERS_DIR loading, and optionally installs
# the rebuilt plugin via ./install_tod_driver.sh.
#
# Logs all output to ./rebuild_tod_driver.log.
#
# Usage:
#   ./rebuild_tod_driver.sh              # Build and verify (no sudo needed)
#   sudo ./rebuild_tod_driver.sh --install  # Build, verify, and install to /usr

set -euo pipefail

DO_INSTALL=0
for arg in "$@"; do
  case "${arg}" in
    --install)
      DO_INSTALL=1
      ;;
    -h|--help)
      echo "Usage: $0 [--install]"
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      echo "Usage: $0 [--install]" >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TOD_DIR="${SCRIPT_DIR}/tod-goodixtls511"
SO_FILE="${TOD_DIR}/libfprint-2-tod1-goodixtls511.so"
TEST_LOAD="${TOD_DIR}/test_tod_load"
LOG_FILE="${SCRIPT_DIR}/rebuild_tod_driver.log"

if [ "${DO_INSTALL}" -eq 1 ] && [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "Please run with sudo to install: sudo $0 --install" >&2
  echo "Or run without --install first, then: sudo ${SCRIPT_DIR}/install_tod_driver.sh" >&2
  exit 1
fi

cleanup_ownership() {
  if [ -n "${SUDO_UID:-}" ] && [ -n "${SUDO_GID:-}" ]; then
    [ -e "${LOG_FILE}" ] && chown "${SUDO_UID}:${SUDO_GID}" "${LOG_FILE}" || true
    for artifact in "${TOD_DIR}"/*.o "${SO_FILE}" "${TEST_LOAD}" "${TOD_DIR}/tod_device_test"; do
      [ -e "${artifact}" ] && chown "${SUDO_UID}:${SUDO_GID}" "${artifact}" || true
    done
  fi
}
trap cleanup_ownership EXIT

{
  echo "=== rebuild_tod_driver.sh started at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
  echo "TOD directory: ${TOD_DIR}"
  echo "Install mode:  ${DO_INSTALL}"

  if [ "${DO_INSTALL}" -eq 0 ] && [ "${EUID:-$(id -u)}" -eq 0 ]; then
    echo "Warning: running as root without --install is unnecessary (build artifact ownership will be restored)."
  fi

  echo ""
  echo "=== 1. Checking build tools & pkg-config dependencies ==="
  missing_pkgs=()
  for cmd in make gcc pkg-config nm ldd; do
    if ! command -v "${cmd}" >/dev/null 2>&1; then
      echo "Missing required command: ${cmd}"
      missing_pkgs+=("build-essential" "pkg-config" "binutils")
    fi
  done

  if command -v pkg-config >/dev/null 2>&1; then
    for mod in libfprint-2-tod-1 libfprint-2 gnutls gio-2.0 gusb; do
      if ! pkg-config --exists "${mod}"; then
        echo "Missing pkg-config module: ${mod}"
        case "${mod}" in
          libfprint-2-tod-1) missing_pkgs+=("libfprint-2-tod-dev") ;;
          libfprint-2)       missing_pkgs+=("libfprint-2-dev") ;;
          gnutls)            missing_pkgs+=("libgnutls28-dev") ;;
          gio-2.0)           missing_pkgs+=("libglib2.0-dev") ;;
          gusb)              missing_pkgs+=("libgusb-dev") ;;
        esac
      else
        echo "  [OK] ${mod} ($(pkg-config --modversion "${mod}"))"
      fi
    done
  fi

  if [ "${#missing_pkgs[@]}" -gt 0 ]; then
    echo ""
    echo "Missing build dependencies. Install them with:"
    echo "  sudo apt install build-essential pkg-config libfprint-2-tod-dev libfprint-2-dev libgnutls28-dev libglib2.0-dev libgusb-dev"
    exit 1
  fi

  echo ""
  echo "=== 2. Building tod-goodixtls511 (make clean all) ==="
  make -C "${TOD_DIR}" clean all
  ls -la "${SO_FILE}" "${TEST_LOAD}" "${TOD_DIR}/tod_device_test"

  echo ""
  echo "=== 3. Verifying exported TOD symbols ==="
  defined_syms="$(nm -D --defined-only "${SO_FILE}")"
  echo "${defined_syms}" | grep -E 'fpi_tod_shared_driver_get_type|fpi_device_goodixtls511_get_type'
  for sym in fpi_tod_shared_driver_get_type fpi_device_goodixtls511_get_type; do
    if ! echo "${defined_syms}" | grep -qw "${sym}"; then
      echo "ERROR: Required symbol ${sym} not exported by ${SO_FILE}" >&2
      exit 1
    fi
  done

  echo ""
  echo "=== 4. Verifying runtime symbol resolution (ldd -r with libfprint-2.so.2) ==="
  undef_out="$(LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libfprint-2.so.2 ldd -r "${SO_FILE}" 2>&1 | grep -i "undefined symbol" || true)"
  if [ -n "${undef_out}" ]; then
    echo "${undef_out}" >&2
    echo "ERROR: Undefined symbols detected in ${SO_FILE}" >&2
    exit 1
  fi
  echo "  [OK] Zero undefined symbols with libfprint-2.so.2 preloaded."

  echo ""
  echo "=== 5. Verifying dynamic TOD plugin load (FP_TOD_DRIVERS_DIR) ==="
  load_out="$(G_MESSAGES_DEBUG=libfprint-tod FP_TOD_DRIVERS_DIR="${TOD_DIR}" "${TEST_LOAD}" 2>&1)"
  echo "${load_out}"
  if ! echo "${load_out}" | grep -q "driver=goodixtls511"; then
    echo "ERROR: test_tod_load did not enumerate driver=goodixtls511" >&2
    exit 1
  fi

  if [ "${DO_INSTALL}" -eq 1 ]; then
    echo ""
    echo "=== 6. Installing plugin via install_tod_driver.sh ==="
    "${SCRIPT_DIR}/install_tod_driver.sh"
  else
    echo ""
    echo "Build and verification succeeded. Run sudo ./install_tod_driver.sh to install."
  fi

  echo "=== rebuild_tod_driver.sh finished at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
} 2>&1 | tee "${LOG_FILE}"

echo "Log saved to: ${LOG_FILE}"
