#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# fetch_firmware.sh
#
# Non-privileged helper script to clone/verify the pinned Goodix firmware
# repository (https://github.com/goodix-fp-linux-dev/goodix-firmware.git)
# at commit 7b9a828d1d14dee587d9c900505233188c23a92d inside
# ./firmware, and verify GF_ST411SEC_APP_12117.bin.
#
# Writes verification output (commit, byte size, SHA-256, CRC-32-MPEG) to:
#   ./fetch_firmware.log
#
# Usage (do NOT use sudo):
#   ./fetch_firmware.sh

set -euo pipefail

if [ "${EUID:-$(id -u)}" -eq 0 ]; then
  echo "Do not run as root; sudo is not needed. Please run: $0" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
FW_URL="https://github.com/goodix-fp-linux-dev/goodix-firmware.git"
FW_DIR="${SCRIPT_DIR}/firmware"
PINNED_COMMIT="7b9a828d1d14dee587d9c900505233188c23a92d"
TARGET_BIN="${FW_DIR}/51x0/GF_ST411SEC_APP_12117.bin"
LOG_FILE="${SCRIPT_DIR}/fetch_firmware.log"

{
  echo "=== fetch_firmware.sh started at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
  echo "Repository:    ${FW_URL}"
  echo "Target dir:    ${FW_DIR}"
  echo "Pinned commit: ${PINNED_COMMIT}"

  if [ -d "${FW_DIR}/.git" ]; then
    echo "Existing git repository found in ${FW_DIR}; fetching updates..."
    git -C "${FW_DIR}" fetch --tags --prune origin
  elif [ -d "${FW_DIR}" ] && [ -n "$(ls -A "${FW_DIR}")" ]; then
    echo "Error: ${FW_DIR} is non-empty and not a git repository." >&2
    exit 1
  else
    echo "Cloning ${FW_URL} into ${FW_DIR}..."
    mkdir -p "$(dirname -- "${FW_DIR}")"
    git clone "${FW_URL}" "${FW_DIR}"
  fi

  echo "Checking out pinned commit ${PINNED_COMMIT}..."
  git -C "${FW_DIR}" checkout --detach "${PINNED_COMMIT}"

  HEAD_COMMIT="$(git -C "${FW_DIR}" rev-parse HEAD)"
  echo "Checked-out HEAD: ${HEAD_COMMIT}"
  if [ "${HEAD_COMMIT}" != "${PINNED_COMMIT}" ]; then
    echo "Error: HEAD ${HEAD_COMMIT} != expected ${PINNED_COMMIT}" >&2
    exit 1
  fi

  if [ ! -f "${TARGET_BIN}" ] || [ ! -s "${TARGET_BIN}" ]; then
    echo "Error: ${TARGET_BIN} is missing or empty." >&2
    exit 1
  fi

  echo "Verified firmware binary: ${TARGET_BIN}"
  python3 - "${TARGET_BIN}" <<'PY'
import hashlib
import os
import sys

path = sys.argv[1]
with open(path, "rb") as fh:
    data = fh.read()

# CRC-32-MPEG-2: poly=0x04C11DB7, init=0xFFFFFFFF, non-reflected, xorout=0
crc = 0xFFFFFFFF
for byte in data:
    crc ^= byte << 24
    for _ in range(8):
        if crc & 0x80000000:
            crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
        else:
            crc = (crc << 1) & 0xFFFFFFFF

print(f"Size (bytes): {len(data)}")
print(f"SHA-256:      {hashlib.sha256(data).hexdigest()}")
print(f"CRC-32-MPEG:  0x{crc:08X}")
PY

  echo "=== fetch_firmware.sh finished at $(date -u +"%Y-%m-%dT%H:%M:%SZ") ==="
} 2>&1 | tee "${LOG_FILE}"

echo "Log saved to: ${LOG_FILE}"
