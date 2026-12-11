#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-2.1-or-later
#
# collect_fingerprint_info.sh
#
# Read-only hardware and kernel diagnostic collector for fingerprint devices.
# Inspects system hardware, USB/PCI/ACPI/SPI/I2C/HID buses, kernel logs/config,
# fprintd/libfprint packages, and block device layout, then writes:
#   - ./fingerprint_diag.log   (text diagnostic report)
#   - ./acpi_tables/           (raw copies of ACPI DSDT and SSDT* tables)
#
# All output is written strictly inside the directory containing this script.
# No network calls are made and no system configuration or mounts are modified.
#
# Usage:
#   sudo ./collect_fingerprint_info.sh

set -u

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "Error: root privileges are required to read DMI, dmesg, lsusb -v, and ACPI tables." >&2
  echo "Please run with sudo: sudo $0" >&2
  exit 1
fi

# Resolve the directory where this script lives so all outputs stay local to it.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOG_FILE="${SCRIPT_DIR}/fingerprint_diag.log"
ACPI_DIR="${SCRIPT_DIR}/acpi_tables"

# Helper to print section headers consistently.
section() {
  printf '\n========================================================================\n'
  printf '=== %s ===\n' "$1"
  printf '========================================================================\n'
}

# Helper to run a command if available, otherwise note its absence.
run_if_present() {
  local cmd="$1"
  shift
  if command -v "$cmd" >/dev/null 2>&1; then
    "$cmd" "$@" 2>&1 || echo "[command '$cmd $*' exited with status $?]"
  else
    echo "[not installed: $cmd]"
  fi
}

# Write the diagnostic report to LOG_FILE (overwriting any previous run).
{
  section "TIMESTAMP & ENVIRONMENT"
  date -u
  echo "Script directory: ${SCRIPT_DIR}"
  echo "Invoked by SUDO_USER=${SUDO_USER:-<unset>}"

  section "KERNEL & OS"
  uname -a
  if [ -r /etc/os-release ]; then
    cat /etc/os-release
  else
    echo "[/etc/os-release not readable]"
  fi

  section "DMI / SMBIOS INFO"
  run_if_present dmidecode -t system -t baseboard
  echo "--- /sys/class/dmi/id summary ---"
  for field in sys_vendor product_name product_version product_family board_vendor board_name bios_vendor bios_version bios_date; do
    if [ -r "/sys/class/dmi/id/${field}" ]; then
      printf '%s: %s\n' "${field}" "$(cat "/sys/class/dmi/id/${field}" 2>/dev/null)"
    fi
  done

  section "USB DEVICES (lsusb, lsusb -t, lsusb -v for non-hub devices)"
  run_if_present lsusb
  echo "--- lsusb -t ---"
  run_if_present lsusb -t
  echo "--- lsusb -v (excluding Linux Foundation root hubs 1d6b:*) ---"
  if command -v lsusb >/dev/null 2>&1; then
    # Extract Bus/Device pairs for non-root-hub USB devices to avoid noisy hub dumps.
    mapfile -t usb_devs < <(lsusb | awk '$6 !~ /^1d6b:/ { gsub(/:/, "", $4); print $2 ":" $4 }')
    if [ "${#usb_devs[@]}" -eq 0 ]; then
      echo "[no non-hub USB devices found]"
    else
      for dev in "${usb_devs[@]}"; do
        echo "--- Device ${dev} ---"
        lsusb -v -s "${dev}" 2>&1 || echo "[lsusb -v -s ${dev} failed]"
      done
    fi
  fi

  section "USB SYSFS SUMMARY (/sys/bus/usb/devices)"
  for udev in /sys/bus/usb/devices/*; do
    [ -e "${udev}" ] || continue
    # Only print top-level USB device nodes (those having idVendor), not interface nodes.
    if [ -r "${udev}/idVendor" ]; then
      vid=$(cat "${udev}/idVendor" 2>/dev/null)
      pid=$(cat "${udev}/idProduct" 2>/dev/null)
      mfr=$(cat "${udev}/manufacturer" 2>/dev/null || true)
      prod=$(cat "${udev}/product" 2>/dev/null || true)
      pwr=$(cat "${udev}/power/runtime_status" 2>/dev/null || true)
      drv=$(basename "$(readlink -f "${udev}/driver" 2>/dev/null)" 2>/dev/null || echo "none")
      echo "$(basename "${udev}") | ${vid}:${pid} | driver=${drv} | runtime=${pwr} | mfr=${mfr} | product=${prod}"
    fi
  done

  section "PCI DEVICES (lspci -nnk)"
  run_if_present lspci -nnk

  section "ACPI DEVICES (/sys/bus/acpi/devices/*)"
  for d in /sys/bus/acpi/devices/*; do
    [ -e "${d}" ] || continue
    hid=$(cat "${d}/hid" 2>/dev/null || true)
    uid=$(cat "${d}/uid" 2>/dev/null || true)
    acp_path=$(cat "${d}/path" 2>/dev/null || true)
    status=$(cat "${d}/status" 2>/dev/null || true)
    modalias=$(cat "${d}/modalias" 2>/dev/null || true)
    phys="none"
    if [ -L "${d}/physical_node" ]; then
      phys=$(readlink -f "${d}/physical_node" 2>/dev/null || readlink "${d}/physical_node" 2>/dev/null || echo "unreadable")
    fi
    echo "$(basename "${d}") | hid=${hid} | uid=${uid} | status=${status} | path=${acp_path} | modalias=${modalias} | physical_node=${phys}"
  done

  section "SPI DEVICES (/sys/bus/spi/devices/*)"
  if compgen -G "/sys/bus/spi/devices/*" >/dev/null; then
    for d in /sys/bus/spi/devices/*; do
      echo "--- $(basename "${d}") ---"
      readlink -f "${d}" 2>/dev/null || true
      grep -H . "${d}/modalias" "${d}/uevent" 2>/dev/null || true
    done
  else
    echo "[no SPI devices present]"
  fi

  section "I2C DEVICES (/sys/bus/i2c/devices/*)"
  if compgen -G "/sys/bus/i2c/devices/*" >/dev/null; then
    for d in /sys/bus/i2c/devices/*; do
      name=$(cat "${d}/name" 2>/dev/null || true)
      mod=$(cat "${d}/modalias" 2>/dev/null || true)
      drv="none"
      [ -L "${d}/driver" ] && drv=$(basename "$(readlink -f "${d}/driver" 2>/dev/null)")
      echo "$(basename "${d}") | name=${name} | driver=${drv} | modalias=${mod}"
    done
  else
    echo "[no I2C devices present]"
  fi

  section "HID DEVICES (/sys/bus/hid/devices/*)"
  if compgen -G "/sys/bus/hid/devices/*" >/dev/null; then
    for d in /sys/bus/hid/devices/*; do
      echo "--- $(basename "${d}") ---"
      readlink -f "${d}" 2>/dev/null || true
      cat "${d}/uevent" 2>/dev/null || true
    done
  else
    echo "[no HID devices present]"
  fi

  section "PLATFORM DEVICES (/sys/bus/platform/devices/* summarized)"
  if compgen -G "/sys/bus/platform/devices/*" >/dev/null; then
    for d in /sys/bus/platform/devices/*; do
      devname=$(basename "${d}")
      drv="none"
      [ -L "${d}/driver" ] && drv=$(basename "$(readlink -f "${d}/driver" 2>/dev/null)")
      mod=$(cat "${d}/modalias" 2>/dev/null || true)
      echo "${devname} | driver=${drv} | modalias=${mod}"
    done
  else
    echo "[no platform devices present]"
  fi

  section "DMESG (filtered hardware/bus/fingerprint/ACPI messages)"
  dmesg_pattern='fingerprint|fprint|goodix|gxfp|synaptics|elan|focal|spi|i2c|pinctrl|amd_sfh|huawei|wmi|acpi.*error|usb'
  if command -v dmesg >/dev/null 2>&1; then
    dmesg -T 2>/dev/null | grep -iE "${dmesg_pattern}" || echo "[no matching dmesg lines]"
  else
    echo "[dmesg not available]"
  fi

  section "LOADED KERNEL MODULES (lsmod)"
  run_if_present lsmod

  section "KERNEL CONFIG CHECKS"
  kver="$(uname -r)"
  cfg_pattern='CONFIG_(.*(SPI|GOODIX|PINCTRL_AMD|FPRINT|HID|I2C).*)'
  if [ -r "/boot/config-${kver}" ]; then
    echo "Source: /boot/config-${kver}"
    grep -E "${cfg_pattern}" "/boot/config-${kver}" || echo "[no matching config options]"
  elif [ -r /proc/config.gz ]; then
    echo "Source: /proc/config.gz"
    zgrep -E "${cfg_pattern}" /proc/config.gz || echo "[no matching config options]"
  else
    echo "[neither /boot/config-${kver} nor /proc/config.gz is readable]"
  fi

  section "FPRINTD & LIBFPRINT PACKAGES / SERVICE STATUS"
  dpkg -l 2>&1 | grep -iE 'fprint|goodix' || echo "[no matching fprint/goodix packages]"
  echo "--- TOD driver directory check ---"
  ls -la /usr/lib/x86_64-linux-gnu/libfprint-2/tod-1/ 2>&1 || true
  echo "--- systemctl status fprintd ---"
  run_if_present systemctl status fprintd --no-pager

  section "STORAGE & MOUNTS (read-only lsblk -f and findmnt)"
  run_if_present lsblk -f
  echo "--- findmnt ---"
  run_if_present findmnt
} > "${LOG_FILE}" 2>&1

# Copy raw ACPI DSDT and SSDT* tables into ./acpi_tables/ if readable.
mkdir -p "${ACPI_DIR}"
copied_tables=0
for tbl in /sys/firmware/acpi/tables/DSDT /sys/firmware/acpi/tables/SSDT*; do
  if [ -r "${tbl}" ]; then
    cp -f "${tbl}" "${ACPI_DIR}/"
    copied_tables=$((copied_tables + 1))
  fi
done

{
  section "ACPI TABLES COPY SUMMARY"
  echo "Copied ${copied_tables} table(s) into ${ACPI_DIR}:"
  ls -la "${ACPI_DIR}" 2>&1 || true
} >> "${LOG_FILE}" 2>&1

# Restore ownership of all created files to the invoking non-root user.
if [ -n "${SUDO_USER:-}" ]; then
  chown -R "${SUDO_USER}:${SUDO_USER}" "${LOG_FILE}" "${ACPI_DIR}"
fi

echo "Diagnostics written to: ${LOG_FILE}"
echo "ACPI tables (${copied_tables}) copied to: ${ACPI_DIR}"
