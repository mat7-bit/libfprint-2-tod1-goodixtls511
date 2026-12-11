#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""
probe_readonly_usb.py

Strictly read-only USB diagnostic probe for the Goodix Fingerprint Device
(VID 0x27c6, PID 0x5110) using libusb-1.0 via Python ctypes.

Safety guarantees:
  - Performs NO device reset (never calls libusb_reset_device).
  - Enforces a hardcoded read-only opcode allowlist inside encode_command():
      {0x00 (nop), 0xA8 (firmware_version), 0xAE (query_mcu_state),
       0xA6 (read_otp), 0xE4 (preset_psk_read)}
  - Never sends 0xE0 (preset_psk_write) or any flash/IAP/reset command.
  - Writes logs strictly to ./usb_probe.log inside this script's directory.

Usage:
  sudo ./probe_readonly_usb.py
"""

import ctypes
import ctypes.util
import datetime
import hashlib
import math
import os
import struct
import sys

VENDOR_ID = 0x27C6
PRODUCT_ID = 0x5110

CHUNK_SIZE = 64
OUTER_FLAG = 0xA0
INNER_ACK_CMD = 0xB0
INNER_CHECKSUM_BASE = 0xAA

# Hardcoded allowlist of strictly read-only opcodes.
ALLOWED_READ_ONLY_CMDS = {0x00, 0xA8, 0xAE, 0xA6, 0xE4}

# libusb constants
LIBUSB_ENDPOINT_DIR_MASK = 0x80
LIBUSB_ENDPOINT_IN = 0x80
LIBUSB_ENDPOINT_OUT = 0x00
LIBUSB_TRANSFER_TYPE_MASK = 0x03
LIBUSB_TRANSFER_TYPE_BULK = 2

LIBUSB_SUCCESS = 0
LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_TIMEOUT = -7

LIBUSB_ERROR_NAMES = {
    0: "LIBUSB_SUCCESS",
    -1: "LIBUSB_ERROR_IO",
    -2: "LIBUSB_ERROR_INVALID_PARAM",
    -3: "LIBUSB_ERROR_ACCESS",
    -4: "LIBUSB_ERROR_NO_DEVICE",
    -5: "LIBUSB_ERROR_NOT_FOUND",
    -6: "LIBUSB_ERROR_BUSY",
    -7: "LIBUSB_ERROR_TIMEOUT",
    -8: "LIBUSB_ERROR_OVERFLOW",
    -9: "LIBUSB_ERROR_PIPE",
    -10: "LIBUSB_ERROR_INTERRUPTED",
    -11: "LIBUSB_ERROR_NO_MEM",
    -12: "LIBUSB_ERROR_NOT_SUPPORTED",
    -99: "LIBUSB_ERROR_OTHER",
}


class LibusbEndpointDescriptor(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bEndpointAddress", ctypes.c_uint8),
        ("bmAttributes", ctypes.c_uint8),
        ("wMaxPacketSize", ctypes.c_uint16),
        ("bInterval", ctypes.c_uint8),
        ("bRefresh", ctypes.c_uint8),
        ("bSynchAddress", ctypes.c_uint8),
        ("extra", ctypes.POINTER(ctypes.c_ubyte)),
        ("extra_length", ctypes.c_int),
    ]


class LibusbInterfaceDescriptor(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bInterfaceNumber", ctypes.c_uint8),
        ("bAlternateSetting", ctypes.c_uint8),
        ("bNumEndpoints", ctypes.c_uint8),
        ("bInterfaceClass", ctypes.c_uint8),
        ("bInterfaceSubClass", ctypes.c_uint8),
        ("bInterfaceProtocol", ctypes.c_uint8),
        ("iInterface", ctypes.c_uint8),
        ("endpoint", ctypes.POINTER(LibusbEndpointDescriptor)),
        ("extra", ctypes.POINTER(ctypes.c_ubyte)),
        ("extra_length", ctypes.c_int),
    ]


class LibusbInterface(ctypes.Structure):
    _fields_ = [
        ("altsetting", ctypes.POINTER(LibusbInterfaceDescriptor)),
        ("num_altsetting", ctypes.c_int),
    ]


class LibusbConfigDescriptor(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("wTotalLength", ctypes.c_uint16),
        ("bNumInterfaces", ctypes.c_uint8),
        ("bConfigurationValue", ctypes.c_uint8),
        ("iConfiguration", ctypes.c_uint8),
        ("bmAttributes", ctypes.c_uint8),
        ("MaxPower", ctypes.c_uint8),
        ("interface", ctypes.POINTER(LibusbInterface)),
        ("extra", ctypes.POINTER(ctypes.c_ubyte)),
        ("extra_length", ctypes.c_int),
    ]


def load_libusb():
    """Load libusb-1.0 shared library via ctypes and configure function signatures."""
    lib_name = ctypes.util.find_library("usb-1.0") or "libusb-1.0.so.0"
    lib = ctypes.CDLL(lib_name)

    lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_init.restype = ctypes.c_int

    lib.libusb_exit.argtypes = [ctypes.c_void_p]
    lib.libusb_exit.restype = None

    lib.libusb_open_device_with_vid_pid.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint16,
        ctypes.c_uint16,
    ]
    lib.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p

    lib.libusb_close.argtypes = [ctypes.c_void_p]
    lib.libusb_close.restype = None

    lib.libusb_get_device.argtypes = [ctypes.c_void_p]
    lib.libusb_get_device.restype = ctypes.c_void_p

    lib.libusb_get_active_config_descriptor.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.POINTER(LibusbConfigDescriptor)),
    ]
    lib.libusb_get_active_config_descriptor.restype = ctypes.c_int

    lib.libusb_free_config_descriptor.argtypes = [
        ctypes.POINTER(LibusbConfigDescriptor)
    ]
    lib.libusb_free_config_descriptor.restype = None

    lib.libusb_kernel_driver_active.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_kernel_driver_active.restype = ctypes.c_int

    lib.libusb_detach_kernel_driver.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_detach_kernel_driver.restype = ctypes.c_int

    lib.libusb_claim_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_claim_interface.restype = ctypes.c_int

    lib.libusb_release_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_release_interface.restype = ctypes.c_int

    lib.libusb_bulk_transfer.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint8,
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_uint,
    ]
    lib.libusb_bulk_transfer.restype = ctypes.c_int

    return lib


def err_str(code):
    return f"{LIBUSB_ERROR_NAMES.get(code, 'LIBUSB_ERROR_UNKNOWN')} ({code})"


def format_hex_ascii(data: bytes) -> str:
    """Format bytes as space-separated hex and printable ASCII."""
    hex_part = " ".join(f"{b:02x}" for b in data)
    ascii_part = "".join(chr(b) if 32 <= b <= 126 else "." for b in data)
    return f"hex=[{hex_part}] ascii=|{ascii_part}|"


def encode_command(cmd: int, data: bytes = b"") -> bytes:
    """
    Encode a Goodix command into 64-byte padded USB packet(s) with 0xA0 outer wrapper.

    Raises ValueError for any opcode outside ALLOWED_READ_ONLY_CMDS.
    """
    if cmd not in ALLOWED_READ_ONLY_CMDS:
        raise ValueError(
            f"Refusing non-allowlisted command 0x{cmd:02X}; "
            f"allowed read-only opcodes: {sorted(hex(c) for c in ALLOWED_READ_ONLY_CMDS)}"
        )

    # Inner frame: [cmd (1B)] [len_incl_chk (2B LE)] [data] [chk (1B)]
    body = bytes([cmd]) + struct.pack("<H", len(data) + 1) + data
    inner_chk = (INNER_CHECKSUM_BASE - sum(body)) & 0xFF
    inner = body + bytes([inner_chk])

    # Outer 0xA0 wrapper: [0xA0] [inner_len (2B LE)] [hdr_chk (1B)]
    hdr_prefix = bytes([OUTER_FLAG]) + struct.pack("<H", len(inner))
    hdr_chk = sum(hdr_prefix) & 0xFF
    packet = hdr_prefix + bytes([hdr_chk]) + inner

    # Pad with NUL bytes to a multiple of 64 bytes
    rem = len(packet) % CHUNK_SIZE
    if rem != 0:
        packet += b"\x00" * (CHUNK_SIZE - rem)
    return packet


def bulk_write(lib, handle, ep_out: int, data: bytes, timeout_ms: int = 1000) -> int:
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    transferred = ctypes.c_int(0)
    rc = lib.libusb_bulk_transfer(
        handle, ep_out, buf, len(data), ctypes.byref(transferred), timeout_ms
    )
    if rc != LIBUSB_SUCCESS:
        raise RuntimeError(f"Bulk OUT failed on 0x{ep_out:02x}: {err_str(rc)}")
    return transferred.value


def bulk_read(lib, handle, ep_in: int, length: int = CHUNK_SIZE, timeout_ms: int = 500):
    buf = (ctypes.c_ubyte * length)()
    transferred = ctypes.c_int(0)
    rc = lib.libusb_bulk_transfer(
        handle, ep_in, buf, length, ctypes.byref(transferred), timeout_ms
    )
    if rc == LIBUSB_ERROR_TIMEOUT:
        return None, rc
    if rc != LIBUSB_SUCCESS:
        raise RuntimeError(f"Bulk IN failed on 0x{ep_in:02x}: {err_str(rc)}")
    return bytes(buf[: transferred.value]), rc


def find_bulk_interface(lib, dev, log):
    """Inspect active USB config descriptor and locate interface with Bulk IN + Bulk OUT."""
    cfg_ptr = ctypes.POINTER(LibusbConfigDescriptor)()
    rc = lib.libusb_get_active_config_descriptor(dev, ctypes.byref(cfg_ptr))
    if rc != LIBUSB_SUCCESS:
        raise RuntimeError(f"libusb_get_active_config_descriptor failed: {err_str(rc)}")

    selected = None
    try:
        cfg = cfg_ptr.contents
        log(
            f"Active configuration: bConfigurationValue={cfg.bConfigurationValue}, "
            f"bNumInterfaces={cfg.bNumInterfaces}, wTotalLength={cfg.wTotalLength}"
        )
        for i in range(cfg.bNumInterfaces):
            iface = cfg.interface[i]
            for alt_idx in range(iface.num_altsetting):
                alt = iface.altsetting[alt_idx]
                ep_in = None
                ep_out = None
                ep_descs = []
                for e_idx in range(alt.bNumEndpoints):
                    ep = alt.endpoint[e_idx]
                    xfer_type = ep.bmAttributes & LIBUSB_TRANSFER_TYPE_MASK
                    direction = ep.bEndpointAddress & LIBUSB_ENDPOINT_DIR_MASK
                    ep_descs.append(
                        f"0x{ep.bEndpointAddress:02x}(type={xfer_type},max={ep.wMaxPacketSize})"
                    )
                    if xfer_type == LIBUSB_TRANSFER_TYPE_BULK:
                        if direction == LIBUSB_ENDPOINT_IN and ep_in is None:
                            ep_in = ep.bEndpointAddress
                        elif direction == LIBUSB_ENDPOINT_OUT and ep_out is None:
                            ep_out = ep.bEndpointAddress
                log(
                    f"  Interface {alt.bInterfaceNumber} alt {alt.bAlternateSetting}: "
                    f"class={alt.bInterfaceClass}/{alt.bInterfaceSubClass}/{alt.bInterfaceProtocol} "
                    f"endpoints=[{', '.join(ep_descs)}]"
                )
                if ep_in is not None and ep_out is not None and selected is None:
                    selected = (alt.bInterfaceNumber, alt.bAlternateSetting, ep_out, ep_in)
    finally:
        lib.libusb_free_config_descriptor(cfg_ptr)

    if selected is None:
        raise RuntimeError("No interface with both Bulk OUT and Bulk IN endpoints found")
    return selected


def drain_bulk_in(lib, handle, ep_in: int, log):
    """Drain any stale bytes from Bulk IN with short 100 ms timeouts."""
    log("Step 1: Draining Bulk IN buffer (100 ms timeout)...")
    drained = 0
    while True:
        chunk, rc = bulk_read(lib, handle, ep_in, CHUNK_SIZE, timeout_ms=100)
        if rc == LIBUSB_ERROR_TIMEOUT:
            log(f"  Bulk IN drained (total stale chunks={drained}).")
            break
        drained += 1
        log(f"  Stale RX chunk #{drained} ({len(chunk)}B): {format_hex_ascii(chunk)}")


def parse_inner_frame(inner: bytes, log):
    """Validate and unpack an inner Goodix frame."""
    if len(inner) < 4:
        log(f"  [!] Inner frame too short ({len(inner)}B): {inner.hex(' ')}")
        return None

    in_cmd = inner[0]
    in_len = struct.unpack("<H", inner[1:3])[0]
    expected_total = 3 + in_len
    if len(inner) < expected_total:
        log(
            f"  [!] Inner length mismatch: header declares len={in_len} "
            f"(total {expected_total}B) but outer frame has {len(inner)}B"
        )
        return None

    frame = inner[:expected_total]
    payload = frame[3:-1]
    rx_chk = frame[-1]
    calc_chk = (INNER_CHECKSUM_BASE - sum(frame[:-1])) & 0xFF
    chk_ok = rx_chk == calc_chk
    log(
        f"  Inner frame: cmd=0x{in_cmd:02X}, len={in_len} (payload={len(payload)}B), "
        f"chk=0x{rx_chk:02X} (expected 0x{calc_chk:02X}, valid={chk_ok})"
    )
    return in_cmd, in_len, payload, chk_ok


def read_response_frames(lib, handle, ep_in: int, log, max_chunks: int = 4):
    """
    Read response frame(s) from Bulk IN, handling 0xB0 ACK frames and multi-chunk
    responses where outer_len > 60.
    """
    frames = []
    chunks_read = 0
    while chunks_read < max_chunks:
        chunk, rc = bulk_read(lib, handle, ep_in, CHUNK_SIZE, timeout_ms=500)
        if rc == LIBUSB_ERROR_TIMEOUT:
            log(f"  RX chunk #{chunks_read + 1}: <TIMEOUT 500ms>")
            break
        chunks_read += 1
        log(f"  RX chunk #{chunks_read} ({len(chunk)}B): {format_hex_ascii(chunk)}")

        if len(chunk) < 4:
            log("  [!] Chunk shorter than 4-byte outer header; stopping frame read.")
            break

        flag = chunk[0]
        outer_len = struct.unpack("<H", chunk[1:3])[0]
        outer_chk = chunk[3]
        calc_outer_chk = sum(chunk[:3]) & 0xFF
        outer_chk_ok = outer_chk == calc_outer_chk
        log(
            f"  Outer header: flag=0x{flag:02X}, len={outer_len}, "
            f"chk=0x{outer_chk:02X} (expected 0x{calc_outer_chk:02X}, valid={outer_chk_ok})"
        )

        payload_buf = bytearray(chunk[4:])
        # If outer_len > 60, read continuation 64-byte chunks until outer_len bytes collected.
        if outer_len > len(payload_buf):
            needed_chunks = math.ceil((4 + outer_len) / CHUNK_SIZE) - 1
            cont_limit = max(max_chunks, chunks_read + needed_chunks)
            while len(payload_buf) < outer_len and chunks_read < cont_limit:
                cont, cont_rc = bulk_read(lib, handle, ep_in, CHUNK_SIZE, timeout_ms=500)
                if cont_rc == LIBUSB_ERROR_TIMEOUT:
                    log(f"  RX continuation chunk #{chunks_read + 1}: <TIMEOUT 500ms>")
                    break
                chunks_read += 1
                log(
                    f"  RX continuation chunk #{chunks_read} ({len(cont)}B): "
                    f"{format_hex_ascii(cont)}"
                )
                payload_buf.extend(cont)

        inner_raw = bytes(payload_buf[:outer_len])
        parsed = parse_inner_frame(inner_raw, log)
        frames.append((flag, outer_len, outer_chk_ok, inner_raw, parsed))

        if parsed is not None:
            in_cmd, _, in_payload, _ = parsed
            if in_cmd == INNER_ACK_CMD:
                acked = f"0x{in_payload[0]:02X}" if in_payload else "<none>"
                log(
                    f"  -> Received 0xB0 ACK frame (acked_cmd={acked}, "
                    f"payload={in_payload.hex(' ')}); continuing read for reply..."
                )
                continue
        # Non-ACK frame (or unparseable frame) received; return collected frames.
        break

    return frames


def decode_probe_result(name: str, frames, log):
    """Log human-readable interpretations of read-only command responses."""
    reply = None
    for _, _, _, _, parsed in frames:
        if parsed is not None and parsed[0] != INNER_ACK_CMD:
            reply = parsed
            break

    if reply is None:
        log(f"  Summary [{name}]: no non-ACK reply frame received.")
        return

    in_cmd, _, payload, _ = reply
    log(f"  Summary [{name}]: reply_cmd=0x{in_cmd:02X}, payload_len={len(payload)}")
    log(f"  Summary [{name}] payload hex: {payload.hex(' ') if payload else '<empty>'}")

    if name == "firmware_version":
        # Strip trailing NUL bytes; log printable ASCII representation.
        text = payload.rstrip(b"\x00").decode("ascii", errors="replace")
        log(f"  Decoded firmware_version ASCII: {text!r}")
    elif name == "preset_psk_read":
        zero_psk_hash = hashlib.sha256(
            (struct.pack(">H", 32) + b"\x00" * 32) * 2
        ).digest()
        log(f"  Reference zero-PSK SHA256: {zero_psk_hash.hex()}")
        matched_offsets = []
        for offset in range(0, max(0, len(payload) - 31)):
            if payload[offset : offset + 32] == zero_psk_hash:
                matched_offsets.append(offset)
        if matched_offsets:
            log(f"  PMK_HASH matches zero-PSK hash at payload offset(s): {matched_offsets}")
        else:
            log("  PMK_HASH does NOT match zero-PSK hash (or payload < 32 bytes).")


def main() -> int:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    log_path = os.path.join(script_dir, "usb_probe.log")

    if os.geteuid() != 0:
        print(
            f"Please run with sudo: sudo {sys.argv[0]}",
            file=sys.stderr,
        )
        return 1

    log_lines = []

    def log(msg: str):
        print(msg)
        log_lines.append(msg)

    lib = None
    ctx = ctypes.c_void_p()
    handle = None
    claimed_iface = None

    try:
        log(f"=== Goodix Read-Only USB Probe ({datetime.datetime.now(datetime.timezone.utc).isoformat()}) ===")
        log(f"Target VID:PID = 0x{VENDOR_ID:04X}:0x{PRODUCT_ID:04X}")
        log(f"Allowlisted read-only opcodes: {[hex(c) for c in sorted(ALLOWED_READ_ONLY_CMDS)]}")

        lib = load_libusb()
        rc = lib.libusb_init(ctypes.byref(ctx))
        if rc != LIBUSB_SUCCESS:
            raise RuntimeError(f"libusb_init failed: {err_str(rc)}")

        handle = lib.libusb_open_device_with_vid_pid(ctx, VENDOR_ID, PRODUCT_ID)
        if not handle:
            raise RuntimeError(
                f"Could not open 0x{VENDOR_ID:04X}:0x{PRODUCT_ID:04X} "
                "(device missing or insufficient permissions)"
            )
        log("Opened USB device handle (without libusb_reset_device).")

        dev = lib.libusb_get_device(handle)
        iface_num, alt_num, ep_out, ep_in = find_bulk_interface(lib, dev, log)
        log(
            f"Selected Interface {iface_num} (alt {alt_num}): "
            f"Bulk OUT=0x{ep_out:02X}, Bulk IN=0x{ep_in:02X}"
        )

        kdrv = lib.libusb_kernel_driver_active(handle, iface_num)
        log(f"libusb_kernel_driver_active(iface={iface_num}) -> {kdrv}")
        if kdrv == 1:
            rc = lib.libusb_detach_kernel_driver(handle, iface_num)
            if rc != LIBUSB_SUCCESS:
                raise RuntimeError(f"libusb_detach_kernel_driver failed: {err_str(rc)}")
            log(f"Detached kernel driver from interface {iface_num}.")

        rc = lib.libusb_claim_interface(handle, iface_num)
        if rc == LIBUSB_ERROR_ACCESS:
            print(f"Please run with sudo: sudo {sys.argv[0]}", file=sys.stderr)
            raise RuntimeError(f"libusb_claim_interface failed: {err_str(rc)}")
        if rc != LIBUSB_SUCCESS:
            raise RuntimeError(f"libusb_claim_interface failed: {err_str(rc)}")
        claimed_iface = iface_num
        log(f"Claimed interface {iface_num}.")

        drain_bulk_in(lib, handle, ep_in, log)

        queries = [
            ("nop", 0x00, b"\x00\x00\x00\x00"),
            ("firmware_version", 0xA8, b""),
            ("query_mcu_state", 0xAE, b"\x55"),
            ("read_otp", 0xA6, b""),
            ("preset_psk_read", 0xE4, struct.pack("<I", 0xBB020003)),
        ]

        log("Step 2: Running strictly read-only queries...")
        for name, cmd, payload in queries:
            log(f"\n--- Query: {name} (cmd=0x{cmd:02X}, payload={payload.hex(' ') or '<empty>'}) ---")
            try:
                tx_pkt = encode_command(cmd, payload)
                for off in range(0, len(tx_pkt), CHUNK_SIZE):
                    chunk = tx_pkt[off : off + CHUNK_SIZE]
                    log(f"  TX chunk #{(off // CHUNK_SIZE) + 1} ({len(chunk)}B): {format_hex_ascii(chunk)}")
                written = bulk_write(lib, handle, ep_out, tx_pkt, timeout_ms=1000)
                log(f"  Bulk OUT transferred {written} bytes.")

                frames = read_response_frames(lib, handle, ep_in, log, max_chunks=4)
                decode_probe_result(name, frames, log)
            except Exception as exc:
                log(f"  [!] Query {name} raised error: {exc}")

        return 0
    except Exception as exc:
        log(f"[FATAL] {exc}")
        return 1
    finally:
        if lib is not None and handle:
            if claimed_iface is not None:
                rc = lib.libusb_release_interface(handle, claimed_iface)
                log(f"\nReleased interface {claimed_iface}: {err_str(rc)}")
            lib.libusb_close(handle)
            log("Closed USB device handle.")
        if lib is not None and ctx:
            lib.libusb_exit(ctx)
            log("Exited libusb context.")

        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(log_lines) + "\n")

        sudo_uid = os.environ.get("SUDO_UID")
        sudo_gid = os.environ.get("SUDO_GID")
        if sudo_uid is not None and sudo_gid is not None:
            os.chown(log_path, int(sudo_uid), int(sudo_gid))
        print(f"Probe log saved to: {log_path}")


if __name__ == "__main__":
    sys.exit(main())
