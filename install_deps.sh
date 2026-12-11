#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# install_deps.sh
#
# Installs system build and runtime dependencies required to fetch firmware,
# provision the Goodix 27c6:5110 sensor, build libfprint-2-tod1-goodixtls511.so,
# and run fprintd/TOD tests on Debian/Ubuntu systems.
#
# Core packages:
#   build-essential pkg-config git python3 fprintd libfprint-2-tod1
#   libfprint-2-tod-dev libfprint-2-dev libgnutls28-dev libgusb-dev
#   libglib2.0-dev libusb-1.0-0
#
# Optional packages (skipped with --no-optional):
#   libpam-fprintd usbutils
#
# Logs output to ./install_deps.log (owned by SUDO_USER) when installing.
#
# Usage:
#   sudo ./install_deps.sh [--no-optional]
#   ./install_deps.sh --dry-run [--no-optional]

set -euo pipefail

DRY_RUN=0
WITH_OPTIONAL=1

usage() {
  cat <<EOF
Usage: $0 [--dry-run] [--no-optional] [-h|--help]

Options:
  --dry-run       Print the apt-get commands without requiring root or installing
  --no-optional   Skip optional packages (libpam-fprintd, usbutils)
  -h, --help      Show this help message
EOF
}

for arg in "$@"; do
  case "${arg}" in
    --dry-run)
      DRY_RUN=1
      ;;
    --no-optional)
      WITH_OPTIONAL=0
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [ "${DRY_RUN}" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
  echo "Please run with sudo: sudo $0" >&2
  exit 1
fi

CORE_PKGS=(
  build-essential
  pkg-config
  git
  python3
  fprintd
  libfprint-2-tod1
  libfprint-2-tod-dev
  libfprint-2-dev
  libgnutls28-dev
  libgusb-dev
  libglib2.0-dev
  libusb-1.0-0
)

OPTIONAL_PKGS=(
  libpam-fprintd
  usbutils
)

PKGS=("${CORE_PKGS[@]}")
if [ "${WITH_OPTIONAL}" -eq 1 ]; then
  PKGS+=("${OPTIONAL_PKGS[@]}")
fi

if [ "${DRY_RUN}" -eq 1 ]; then
  echo "apt-get update"
  echo "apt-get install -y ${PKGS[*]}"
  exit 0
fi

if ! command -v apt-get >/dev/null 2>&1; then
  echo "Error: apt-get not found. This script targets Debian/Ubuntu systems." >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOG_FILE="${SCRIPT_DIR}/install_deps.log"

cleanup_ownership() {
  if [ -n "${SUDO_UID:-}" ] && [ -n "${SUDO_GID:-}" ] && [ -e "${LOG_FILE}" ]; then
    chown "${SUDO_UID}:${SUDO_GID}" "${LOG_FILE}" || true
  fi
}
trap cleanup_ownership EXIT

{
  echo "=== install_deps.sh started at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
  echo "Include optional packages: ${WITH_OPTIONAL}"
  echo "Packages: ${PKGS[*]}"
  echo ""

  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y "${PKGS[@]}"

  echo ""
  echo "=== install_deps.sh finished at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
} 2>&1 | tee "${LOG_FILE}"

echo "Log saved to: ${LOG_FILE}"
