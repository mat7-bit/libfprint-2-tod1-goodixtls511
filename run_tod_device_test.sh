#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# run_tod_device_test.sh
#
# Wrapper script to test the locally built libfprint-2-tod1-goodixtls511.so
# plugin via FP_TOD_DRIVERS_DIR without installing anything into /usr.
#
# Modes:
#   open    - Opens and closes the sensor via libfprint (default)
#   enroll  - Enrolls a fingerprint and saves serialized FpPrint to
#             ./tod-goodixtls511/test_print.bin
#   verify  - Loads ./tod-goodixtls511/test_print.bin and verifies a finger tap
#   cancel  - Tests two back-to-back cancelled fp_device_verify calls
#
# Logs stdout/stderr and G_MESSAGES_DEBUG=all to ./tod_device_test.log and
# restores file ownership to SUDO_UID:SUDO_GID on exit.
#
# Usage:
#   sudo ./run_tod_device_test.sh [open|enroll|verify|cancel]

set -uo pipefail

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "Please run with sudo: sudo $0 [open|enroll|verify|cancel]" >&2
  exit 1
fi

MODE="${1:-open}"
case "${MODE}" in
  open|enroll|verify|cancel) ;;
  *)
    echo "Usage: sudo $0 [open|enroll|verify|cancel]" >&2
    exit 2
    ;;
esac

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TOD_DIR="${SCRIPT_DIR}/tod-goodixtls511"
TEST_BIN="${TOD_DIR}/tod_device_test"
PRINT_FILE="${TOD_DIR}/test_print.bin"
LOG_FILE="${SCRIPT_DIR}/tod_device_test.log"

cleanup_ownership() {
  if [ -n "${SUDO_UID:-}" ] && [ -n "${SUDO_GID:-}" ]; then
    [ -e "${LOG_FILE}" ] && chown "${SUDO_UID}:${SUDO_GID}" "${LOG_FILE}" || true
    [ -e "${PRINT_FILE}" ] && chown "${SUDO_UID}:${SUDO_GID}" "${PRINT_FILE}" || true
  fi
}
trap cleanup_ownership EXIT

if [ ! -x "${TEST_BIN}" ] || [ ! -f "${TOD_DIR}/libfprint-2-tod1-goodixtls511.so" ]; then
  echo "Error: missing built plugin or test binary in ${TOD_DIR}. Run 'make -C ${TOD_DIR}' first." >&2
  exit 1
fi

export FP_TOD_DRIVERS_DIR="${TOD_DIR}"
export G_MESSAGES_DEBUG="all"

"${TEST_BIN}" "${MODE}" 2>&1 | tee "${LOG_FILE}"
rc=${PIPESTATUS[0]}

echo "Log saved to: ${LOG_FILE}"
exit "${rc}"
