# Goodix 27c6:5110 (`goodixtls511`) Standalone `libfprint-2-tod1` Driver

Standalone [`libfprint-2-tod1`](https://gitlab.freedesktop.org/3v1n0/libfprint-tod) driver plugin (`goodixtls511`) and USB provisioning/diagnostic tooling for the **Goodix `27c6:5110`** fingerprint sensor.

Tested on a **Huawei MateBook 14 AMD 2020 (`KLVL-WXX9`)** running **Ubuntu 26.04 LTS** (`x86_64`) with `libfprint-2-tod1` `1:1.95.1+tod1-0ubuntu2`.

---

## Why This Repo Exists & Key Features

- **No replacing system `libfprint` or `fprintd`:** Upstream `goodixtls` forks target `libfprint 1.94.x`, whereas modern Ubuntu releases ship `libfprint-2-2` / `libfprint-2-tod1` (`1.95.1+tod1`). This repository compiles a standalone TOD1 shared object installed into `/usr/lib/x86_64-linux-gnu/libfprint-2/tod-1/libfprint-2-tod1-goodixtls511.so`, leaving Ubuntu's system `libfprint` and `fprintd` packages untouched.
- **TLS 1.2 DHE-PSK + pure-C `sigfm` (no OpenCV):** Adapts `buxel/libfprint`'s `goodix511` driver using GnuTLS for the sensor's TLS 1.2 DHE-PSK link and the pure-C `sigfm` matcher (FAST-9 + BRIEF-256 + RANSAC) with no OpenCV dependency.
- **Reliable cancellation & calibration clamping:**
  - Implements `dev_cls->cancel` (`dev_cancel`, `goodix_cancel_pending()`, `goodix_tls_fail()`, and `goodix_dev_deinit()` idle recovery) so falling back to a password or pressing `Ctrl+C` during `sudo` / lock-screen prompts does not hang `fprintd`.
  - Clamps subtraction inside `linear_subtract_inplace()` to `[0, G_MAXUINT16]` to prevent `guint16` underflow/wraparound on calibration subtraction.
- **Safe pre-flash validation:** `provision_5110_iap.py` validates the local `GF_ST411SEC_APP_12117.bin` firmware image (existence, size bounds, SHA-256, and CRC-32-MPEG) *before* opening USB or erasing the sensor's APP firmware into IAP mode.

---

## Important Warnings (Read Before Running)

1. **IAP Firmware Flash (`MILAN_ST411SEC_IAP_12101` → `GF_ST411SEC_APP_12117.bin`):** On `27c6:5110`, `preset_psk_write` (`0xE0`) is not accepted in `APP` mode. Provisioning the Linux all-zero PSK requires erasing APP firmware to enter `MILAN_ST411SEC_IAP_12101`, writing `PSK_WHITE_BOX`, and flashing `GF_ST411SEC_APP_12117.bin`. **Keep AC power connected and do not interrupt or unplug/suspend during flashing.**
2. **Windows Dual-Boot PSK Impact:** Writing the Linux zero-PSK overwrites the sensor's stored PSK and breaks any existing Windows Hello fingerprint setup on the same hardware. Booting Windows later may re-provision a Windows PSK onto the sensor, in which case Linux authentication will stop working until you re-run `provision_5110_iap.py` (or disable the fingerprint device in Windows Device Manager).
3. **Proprietary Firmware Not Bundled:** Goodix firmware binaries are proprietary and are **not** included in this repository. Use `./fetch_firmware.sh` to clone them directly from [`goodix-fp-linux-dev/goodix-firmware`](https://github.com/goodix-fp-linux-dev/goodix-firmware) into `./firmware/`.

---

## Repository Layout

| Path | Purpose |
| --- | --- |
| `tod-goodixtls511/` | C sources (`goodix*.{c,h}`, `sigfm.{c,h}`), standalone TOD test binaries (`test_tod_load.c`, `tod_device_test.c`), and `Makefile`. |
| `install_deps.sh` | Installs Ubuntu/Debian build, TOD, and runtime `apt` packages (`--dry-run`, `--no-optional`). |
| `probe_readonly_usb.py` | Strictly read-only `libusb-1.0` probe (`0x00`, `0xA8`, `0xAE`, `0xA6`, `0xE4`); writes `./usb_probe.log`. |
| `fetch_firmware.sh` | Clones `goodix-fp-linux-dev/goodix-firmware` at pinned commit `7b9a828d1d14dee587d9c900505233188c23a92d` into `./firmware/` and verifies `51x0/GF_ST411SEC_APP_12117.bin`. |
| `provision_5110_iap.py` | IAP zero-PSK provisioner and `GF_ST411SEC_APP_12117.bin` flasher (`--dry-run-encode`); writes `./provision_5110_iap.log`. |
| `rebuild_tod_driver.sh` | Runs `make -C tod-goodixtls511 clean all`, checks exported symbols (`nm`), runtime linkage (`ldd -r`), and `FP_TOD_DRIVERS_DIR` loading (`test_tod_load`); optional `--install`. |
| `run_tod_device_test.sh` | Runs `tod_device_test` (`open`, `enroll`, `verify`, `cancel`) via `FP_TOD_DRIVERS_DIR` without touching `/usr`. |
| `install_tod_driver.sh` | Installs `libfprint-2-tod1-goodixtls511.so` into `/usr/lib/x86_64-linux-gnu/libfprint-2/tod-1/`, restarts `fprintd`, and checks `fprintd-list`. |
| `uninstall_tod_driver.sh` | Removes the installed `.so` from `/usr/lib/x86_64-linux-gnu/libfprint-2/tod-1/` and restarts `fprintd`. |
| `collect_fingerprint_info.sh` | Read-only hardware/USB/PCI/ACPI/kernel/fprintd diagnostic collector (`./fingerprint_diag.log` + `./acpi_tables/`). |
| `COPYING` | `LGPL-2.1` license text. |
| `.gitignore` | Ignores build outputs (`*.o`, `*.so`, `test_tod_load`, `tod_device_test`), `test_print.bin`, `*.log`, `acpi_tables/`, `firmware/`, etc. |

---

## Step-by-Step Guide & Script Reference

All scripts write their logs inside this repository directory (and restore file ownership to `$SUDO_UID:$SUDO_GID` when invoked with `sudo`).

### Step 1: Install Dependencies

Run the dependency installer on Ubuntu/Debian:
```bash
sudo ./install_deps.sh
```

Supported flags:
- `--dry-run` — Prints the `apt-get update` and `apt-get install -y ...` commands without requiring `sudo` or modifying packages.
- `--no-optional` — Skips optional packages (`libpam-fprintd`, `usbutils`).
- `-h` / `--help` — Prints usage information.

Core packages installed: `build-essential`, `pkg-config`, `git`, `python3`, `fprintd`, `libfprint-2-tod1`, `libfprint-2-tod-dev`, `libfprint-2-dev`, `libgnutls28-dev`, `libgusb-dev`, `libglib2.0-dev`, `libusb-1.0-0`. Optional packages (included by default): `libpam-fprintd`, `usbutils`.

Writes output to `./install_deps.log`. Or install manually via `apt`:
```bash
sudo apt update
sudo apt install -y \
  build-essential pkg-config git python3 fprintd \
  libfprint-2-tod1 libfprint-2-tod-dev libfprint-2-dev \
  libgnutls28-dev libgusb-dev libglib2.0-dev libusb-1.0-0 \
  libpam-fprintd usbutils
```

---

### Step 2: Read-Only USB Probe (Optional)

Confirm that `27c6:5110` is present and inspect its current firmware version and PSK status without resetting or modifying the sensor:
```bash
sudo ./probe_readonly_usb.py
```

`probe_readonly_usb.py` enforces a hardcoded read-only opcode allowlist (`ALLOWED_READ_ONLY_CMDS`):
- `0x00` (`nop`)
- `0xA8` (`firmware_version`)
- `0xAE` (`query_mcu_state`)
- `0xA6` (`read_otp`)
- `0xE4` (`preset_psk_read`, flags `0xBB020003`)

It never calls `libusb_reset_device` and never sends `0xE0` or any IAP/flash/reset command. Output is saved to `./usb_probe.log`.

---

### Step 3: Fetch Firmware & Provision Zero-PSK

> **When to skip:** If Step 2 (`usb_probe.log`) already reports `firmware_version = 'GF_ST411SEC_APP_12117'` and `PMK_HASH` starting with `ba1a8603` (`ba1a86037c1d3c71c3af344955bd69a9a9861d9e911fa24985b677e8dbd72d43`), your sensor is already provisioned for Linux and you can skip directly to **Step 4**.

1. Fetch and verify the pinned firmware (do **not** use `sudo`):
   ```bash
   ./fetch_firmware.sh
   ```
   This clones `https://github.com/goodix-fp-linux-dev/goodix-firmware.git` into `./firmware`, checks out pinned commit `7b9a828d1d14dee587d9c900505233188c23a92d`, verifies `./firmware/51x0/GF_ST411SEC_APP_12117.bin`, and logs its byte size, SHA-256, and CRC-32-MPEG to `./fetch_firmware.log`.

2. *(Optional)* Verify packet encoding, allowlist enforcement, and CRC-32-MPEG test vector without touching USB:
   ```bash
   ./provision_5110_iap.py --dry-run-encode
   ```

3. Provision zero-PSK and flash `GF_ST411SEC_APP_12117.bin` (on AC power, without interrupting):
   ```bash
   sudo ./provision_5110_iap.py
   ```
   What it does:
   - Validates `./firmware/51x0/GF_ST411SEC_APP_12117.bin` (existence, size `32768..524288`, SHA-256, CRC-32-MPEG) before opening USB.
   - Exits `0` immediately if already on `GF_ST411SEC_APP_12117` with `PMK_HASH == ba1a8603...`.
   - Transitions `GF_ST411SEC_APP_*` → `MILAN_ST411SEC_IAP_12101` via `mcu_erase_app` (`0xA4`).
   - Writes the 96-byte `PSK_WHITE_BOX` via `preset_psk_write` (`0xE0`) and verifies `preset_psk_read` (`0xE4`) returns `PMK_HASH == ba1a8603...` before flashing.
   - Flashes `GF_ST411SEC_APP_12117.bin` in 1008-byte chunks (`0xF0`), verifies CRC-32-MPEG (`0xF4`), soft-resets the MCU (`0xA2`), and verifies `GF_ST411SEC_APP_12117` + zero-PSK.
   - Logs to `./provision_5110_iap.log`.

---

### Step 4: Build & Verify the TOD Plugin

Build the plugin and run static/dynamic checks (no `sudo` required):
```bash
./rebuild_tod_driver.sh
```

What `rebuild_tod_driver.sh` does:
1. Checks required tools (`make`, `gcc`, `pkg-config`, `nm`, `ldd`) and `pkg-config` modules (`libfprint-2-tod-1`, `libfprint-2`, `gnutls`, `gio-2.0`, `gusb`).
2. Runs `make -C tod-goodixtls511 clean all`, building:
   - `tod-goodixtls511/libfprint-2-tod1-goodixtls511.so`
   - `tod-goodixtls511/test_tod_load`
   - `tod-goodixtls511/tod_device_test`
3. Verifies exported TOD entry-point symbols with `nm -D --defined-only`:
   - `fpi_tod_shared_driver_get_type`
   - `fpi_device_goodixtls511_get_type`
4. Verifies runtime symbol resolution using `LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libfprint-2.so.2 ldd -r` (zero undefined symbols).
5. Runs `G_MESSAGES_DEBUG=libfprint-tod FP_TOD_DRIVERS_DIR=./tod-goodixtls511 ./tod-goodixtls511/test_tod_load` and asserts `driver=goodixtls511` is enumerated.

Logs output to `./rebuild_tod_driver.log`. Passing `--install` (with `sudo`) also invokes `./install_tod_driver.sh` at the end.

---

### Step 5: Isolated End-to-End Test (Before System Install)

Test the locally built `.so` using `FP_TOD_DRIVERS_DIR` without installing anything into `/usr`:
```bash
sudo ./run_tod_device_test.sh open
sudo ./run_tod_device_test.sh enroll
sudo ./run_tod_device_test.sh verify
sudo ./run_tod_device_test.sh cancel
```

Modes:
- `open` *(default)* — Opens and closes the sensor via `libfprint`.
- `enroll` — Enrolls a fingerprint (20 stages) and saves the serialized `FpPrint` to `./tod-goodixtls511/test_print.bin`.
- `verify` — Loads `./tod-goodixtls511/test_print.bin` and verifies a finger tap.
- `cancel` — Exercises two back-to-back cancelled `fp_device_verify` calls and checks `G_IO_ERROR_CANCELLED`.

Logs `G_MESSAGES_DEBUG=all` output to `./tod_device_test.log`.

> **Enrollment tip:** The pure-C `sigfm` matcher uses **unsteered `BRIEF-256`** descriptors on a small 64×80 sensor (44×60 active area). During all 20 enrollment taps, keep your finger at a **consistent natural angle and placement** (avoid twisting your finger between taps) for reliable verification.

---

### Step 6: System Installation & PAM

Install the verified plugin into the system TOD directory:
```bash
sudo ./install_tod_driver.sh
```

This copies `tod-goodixtls511/libfprint-2-tod1-goodixtls511.so` to `/usr/lib/x86_64-linux-gnu/libfprint-2/tod-1/libfprint-2-tod1-goodixtls511.so`, restarts `fprintd.service`, runs `fprintd-list` for `$SUDO_USER`, and writes `./install_tod_driver.log`. (Ubuntu's `/usr/lib/udev/hwdb.d/60-autosuspend-libfprint-2.hwdb` already configures `usb:v27C6p5110*` with `ID_AUTOSUSPEND=1` and `ID_PERSIST=0`, so no extra udev/hwdb rule is installed.)

Confirm `fprintd` sees the sensor:
```bash
fprintd-list "$USER"
```

Enroll your finger(s) via **Ubuntu Settings → Users → Fingerprint Login** or via CLI:
```bash
fprintd-enroll
```

Optionally enable fingerprint authentication for `sudo`, lock screen, and PAM login:
```bash
sudo pam-auth-update --enable fprintd
```

---

## Maintenance, Diagnostics & Uninstall

- **Rebuild and reinstall (e.g., after `libfprint` / system updates):**
  ```bash
  sudo ./rebuild_tod_driver.sh --install
  ```
- **Uninstall the plugin from `/usr` and restart `fprintd`:**
  ```bash
  sudo ./uninstall_tod_driver.sh
  ```
  Writes output to `./uninstall_tod_driver.log`.
- **Collect read-only hardware/system diagnostics:**
  ```bash
  sudo ./collect_fingerprint_info.sh
  ```
  Writes `./fingerprint_diag.log` and copies ACPI `DSDT` / `SSDT*` tables into `./acpi_tables/`.
  > **Privacy warning:** `fingerprint_diag.log` and `acpi_tables/` contain local machine details (DMI/SMBIOS serials or board info, USB serials, partition UUIDs/`lsblk -f`/`findmnt`, and ACPI tables). **Review and redact sensitive lines before sharing any diagnostic logs publicly.**

---

## Credits & License

- **License:** **LGPL-2.1-or-later** (see [`COPYING`](COPYING)).
- **Upstream driver & matcher:** Adapted from [`buxel/libfprint`](https://github.com/buxel/libfprint) (`goodixtls-upstream-mr` branch) — Goodix 511 `goodixtls` driver and pure-C `sigfm` (FAST-9 + BRIEF-256 + RANSAC) matcher.
- **Provisioning protocol:** Based on [`goodix-fp-linux-dev/goodix-fp-dump`](https://github.com/goodix-fp-linux-dev/goodix-fp-dump) (MIT License) IAP and `PSK_WHITE_BOX` provisioning flow.
- **Firmware:** Downloaded separately by the user from [`goodix-fp-linux-dev/goodix-firmware`](https://github.com/goodix-fp-linux-dev/goodix-firmware).

---

## Note

This repository is **100% AI-generated**, tested on the author's local machine, and provided **with no warranty**. Use at your own risk.
