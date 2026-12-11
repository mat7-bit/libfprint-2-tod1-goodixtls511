#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""
provision_5110_iap.py

Auditable Goodix 27c6:5110 provisioning tool implementing the exact IAP flow
from upstream goodix-fp-dump (driver_51x0.py + goodix.py + protocol.py):
  1. Verify local firmware binary GF_ST411SEC_APP_12117.bin BEFORE opening USB.
  2. Open 27c6:5110 (Interface 1 Bulk OUT 0x01 / IN 0x81), without libusb_reset_device.
  3. Run init sequence: nop() -> enable_chip(True) -> nop(), read firmware_version & PSK.
  4. If already GF_ST411SEC_APP_12117 with PMK_HASH == ba1a8603..., exit 0 cleanly.
  5. If GF_ST411SEC_APP_*, call mcu_erase_app(0, False), wait for USB disconnect &
     re-enumeration, and verify MILAN_ST411SEC_IAP_12101.
  6. If in MILAN_ST411SEC_IAP_12101, write 96B PSK_WHITE_BOX via preset_psk_write(0xE0)
     and verify preset_psk_read(0xE4) == ba1a8603... BEFORE flashing firmware.
  7. Flash GF_ST411SEC_APP_12117.bin in 1008-byte chunks (0xF0), verify CRC-32-MPEG
     via check_firmware(0xF4), soft-reset MCU via reset(False, True, 20) (0xA2), wait
     for re-enumeration, and verify GF_ST411SEC_APP_12117 + PMK_HASH == ba1a8603...

Usage:
  sudo ./provision_5110_iap.py
  ./provision_5110_iap.py --dry-run-encode   (no USB access; validates opcodes & CRC-32-MPEG)
"""

import ctypes
import ctypes.util
import datetime
import hashlib
import os
import struct
import sys
import time

VENDOR_ID = 0x27C6
PRODUCT_ID = 0x5110

CHUNK_SIZE = 64
OUTER_FLAG = 0xA0
INNER_ACK_CMD = 0xB0
INNER_CHECKSUM_BASE = 0xAA
INNER_NO_CHECKSUM_VAL = 0x88

CMD_NOP = 0x00
CMD_ENABLE_CHIP = 0x96
CMD_RESET = 0xA2
CMD_MCU_ERASE_APP = 0xA4
CMD_FIRMWARE_VERSION = 0xA8
CMD_QUERY_MCU_STATE = 0xAE
CMD_PRESET_PSK_WRITE = 0xE0
CMD_PRESET_PSK_READ = 0xE4
CMD_WRITE_FIRMWARE = 0xF0
CMD_CHECK_FIRMWARE = 0xF4

# Strictly allow only the opcodes required by the verified driver_51x0.py flow.
ALLOWED_CMDS = {
    CMD_NOP,
    CMD_ENABLE_CHIP,
    CMD_RESET,
    CMD_MCU_ERASE_APP,
    CMD_FIRMWARE_VERSION,
    CMD_QUERY_MCU_STATE,
    CMD_PRESET_PSK_WRITE,
    CMD_PRESET_PSK_READ,
    CMD_WRITE_FIRMWARE,
    CMD_CHECK_FIRMWARE,
}

TARGET_FIRMWARE = "GF_ST411SEC_APP_12117"
IAP_FIRMWARE = "MILAN_ST411SEC_IAP_12101"
APP_FW_PREFIX = "GF_ST411SEC_APP_"

FW_CHUNK_SIZE = 1008
MIN_FW_SIZE = 32768
MAX_FW_SIZE = 524288

PSK_READ_FLAGS = 0xBB020003
PSK_WRITE_FLAGS = 0xBB010003

PSK_WHITE_BOX = bytes.fromhex(
    "ec35ae3abb45ed3f12c4751f1e5c2cc05b3c5452e9104d9f2a3118644f37a04b"
    "6fd66b1d97cf80f1345f76c84f03ff30bb51bf308f2a9875c41e6592cd2a2f9e"
    "60809b17b5316037b69bb2fa5d4c8ac31edb3394046ec06bbdacc57da6a756c5"
)
PMK_HASH = bytes.fromhex(
    "ba1a86037c1d3c71c3af344955bd69a9a9861d9e911fa24985b677e8dbd72d43"
)

# libusb constants
LIBUSB_ENDPOINT_DIR_MASK = 0x80
LIBUSB_ENDPOINT_IN = 0x80
LIBUSB_ENDPOINT_OUT = 0x00
LIBUSB_TRANSFER_TYPE_MASK = 0x03
LIBUSB_TRANSFER_TYPE_BULK = 2

LIBUSB_SUCCESS = 0
LIBUSB_ERROR_IO = -1
LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_NO_DEVICE = -4
LIBUSB_ERROR_TIMEOUT = -7
LIBUSB_ERROR_PIPE = -9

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


def crc32_mpeg(data: bytes) -> int:
    """Compute CRC-32/MPEG-2 (poly=0x04C11DB7, init=0xFFFFFFFF, non-reflected, xorout=0)."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def load_libusb():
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

    lib.libusb_control_transfer.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.c_uint16,
        ctypes.c_uint,
    ]
    lib.libusb_control_transfer.restype = ctypes.c_int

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


def err_str(code: int) -> str:
    return f"{LIBUSB_ERROR_NAMES.get(code, 'LIBUSB_ERROR_UNKNOWN')} ({code})"


def encode_command(cmd: int, data: bytes = b"", checksum: bool = True) -> bytes:
    """Encode an allowlisted Goodix command into 64-byte padded USB packet(s)."""
    if cmd not in ALLOWED_CMDS:
        raise ValueError(
            f"Refusing non-allowlisted command 0x{cmd:02X}; "
            f"allowed: {[hex(c) for c in sorted(ALLOWED_CMDS)]}"
        )

    body = bytes([cmd]) + struct.pack("<H", len(data) + 1) + data
    chk = (INNER_CHECKSUM_BASE - sum(body)) & 0xFF if checksum else INNER_NO_CHECKSUM_VAL
    inner = body + bytes([chk])

    hdr_prefix = bytes([OUTER_FLAG]) + struct.pack("<H", len(inner))
    hdr_chk = sum(hdr_prefix) & 0xFF
    packet = hdr_prefix + bytes([hdr_chk]) + inner

    rem = len(packet) % CHUNK_SIZE
    if rem != 0:
        packet += b"\x00" * (CHUNK_SIZE - rem)
    return packet


def usb_get_status(lib, handle, timeout_ms: int = 500) -> int:
    """Send USB standard GET_STATUS control request (matches goodix-fp-dump/protocol.py)."""
    buf = (ctypes.c_ubyte * 2)()
    return lib.libusb_control_transfer(handle, 0x80, 0x00, 0, 0, buf, 2, timeout_ms)


def bulk_write(lib, handle, ep_out: int, data: bytes, timeout_ms: int = 2000) -> int:
    total = 0
    for off in range(0, len(data), CHUNK_SIZE):
        chunk = data[off : off + CHUNK_SIZE]
        buf = (ctypes.c_ubyte * len(chunk)).from_buffer_copy(chunk)
        transferred = ctypes.c_int(0)
        rc = lib.libusb_bulk_transfer(
            handle, ep_out, buf, len(chunk), ctypes.byref(transferred), timeout_ms
        )
        if rc != LIBUSB_SUCCESS:
            raise RuntimeError(
                f"Bulk OUT failed at offset {off} on 0x{ep_out:02x}: {err_str(rc)}"
            )
        total += transferred.value
    return total


def bulk_read(lib, handle, ep_in: int, length: int = CHUNK_SIZE, timeout_ms: int = 2000):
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


def find_bulk_interface(lib, dev):
    cfg_ptr = ctypes.POINTER(LibusbConfigDescriptor)()
    rc = lib.libusb_get_active_config_descriptor(dev, ctypes.byref(cfg_ptr))
    if rc != LIBUSB_SUCCESS:
        raise RuntimeError(f"libusb_get_active_config_descriptor failed: {err_str(rc)}")

    selected = None
    try:
        cfg = cfg_ptr.contents
        for i in range(cfg.bNumInterfaces):
            iface = cfg.interface[i]
            for alt_idx in range(iface.num_altsetting):
                alt = iface.altsetting[alt_idx]
                ep_in = None
                ep_out = None
                for e_idx in range(alt.bNumEndpoints):
                    ep = alt.endpoint[e_idx]
                    xfer_type = ep.bmAttributes & LIBUSB_TRANSFER_TYPE_MASK
                    direction = ep.bEndpointAddress & LIBUSB_ENDPOINT_DIR_MASK
                    if xfer_type == LIBUSB_TRANSFER_TYPE_BULK:
                        if direction == LIBUSB_ENDPOINT_IN and ep_in is None:
                            ep_in = ep.bEndpointAddress
                        elif direction == LIBUSB_ENDPOINT_OUT and ep_out is None:
                            ep_out = ep.bEndpointAddress
                if ep_in is not None and ep_out is not None and selected is None:
                    selected = (alt.bInterfaceNumber, alt.bAlternateSetting, ep_out, ep_in)
    finally:
        lib.libusb_free_config_descriptor(cfg_ptr)

    if selected is None:
        raise RuntimeError("No interface with both Bulk OUT and Bulk IN endpoints found")
    return selected


def parse_inner_frame(inner: bytes):
    if len(inner) < 4:
        raise ValueError(f"Inner frame too short ({len(inner)}B): {inner.hex(' ')}")
    in_cmd = inner[0]
    in_len = struct.unpack("<H", inner[1:3])[0]
    expected_total = 3 + in_len
    if len(inner) < expected_total:
        raise ValueError(
            f"Inner length mismatch: declares len={in_len} (total {expected_total}B), got {len(inner)}B"
        )
    frame = inner[:expected_total]
    payload = frame[3:-1]
    rx_chk = frame[-1]
    calc_chk = (INNER_CHECKSUM_BASE - sum(frame[:-1])) & 0xFF
    if rx_chk != calc_chk:
        raise ValueError(
            f"Inner checksum mismatch for cmd 0x{in_cmd:02X}: got 0x{rx_chk:02X}, expected 0x{calc_chk:02X}"
        )
    return in_cmd, payload


def send_cmd(
    lib,
    handle,
    ep_out: int,
    ep_in: int,
    cmd: int,
    data: bytes,
    expect_reply: bool = True,
    checksum: bool = True,
    timeout_ms: int = 2000,
    ignore_ack_timeout: bool = False,
):
    pkt = encode_command(cmd, data, checksum=checksum)
    bulk_write(lib, handle, ep_out, pkt, timeout_ms=timeout_ms)

    got_ack = False
    for _ in range(4):
        chunk, rc = bulk_read(lib, handle, ep_in, CHUNK_SIZE, timeout_ms=timeout_ms)
        if rc == LIBUSB_ERROR_TIMEOUT:
            if ignore_ack_timeout and not got_ack:
                return None
            raise TimeoutError(f"cmd 0x{cmd:02X}: Bulk IN timed out (got_ack={got_ack})")
        if len(chunk) < 4:
            raise ValueError(f"cmd 0x{cmd:02X}: short outer header ({len(chunk)}B)")

        flag = chunk[0]
        outer_len = struct.unpack("<H", chunk[1:3])[0]
        outer_chk = chunk[3]
        calc_outer_chk = sum(chunk[:3]) & 0xFF
        if flag != OUTER_FLAG or outer_chk != calc_outer_chk:
            raise ValueError(
                f"cmd 0x{cmd:02X}: invalid outer header flag=0x{flag:02X} chk=0x{outer_chk:02X} "
                f"(expected 0x{calc_outer_chk:02X})"
            )

        payload_buf = bytearray(chunk[4:])
        while len(payload_buf) < outer_len:
            cont, cont_rc = bulk_read(lib, handle, ep_in, CHUNK_SIZE, timeout_ms=timeout_ms)
            if cont_rc == LIBUSB_ERROR_TIMEOUT:
                raise TimeoutError(f"cmd 0x{cmd:02X}: timed out on continuation chunk")
            payload_buf.extend(cont)

        in_cmd, in_payload = parse_inner_frame(bytes(payload_buf[:outer_len]))
        if in_cmd == INNER_ACK_CMD:
            if len(in_payload) < 2 or in_payload[0] != cmd or not (in_payload[1] & 0x01):
                raise ValueError(f"cmd 0x{cmd:02X}: unexpected 0xB0 ACK {in_payload.hex(' ')}")
            got_ack = True
            if not expect_reply:
                return None
            continue
        if in_cmd != cmd:
            raise ValueError(f"cmd 0x{cmd:02X}: unexpected reply cmd 0x{in_cmd:02X}")
        return in_payload

    raise RuntimeError(f"cmd 0x{cmd:02X}: exceeded max ACK frames")


class GoodixUSB:
    """Thin libusb session wrapper matching driver_51x0.py's open/init/disconnect lifecycle."""

    def __init__(self, lib, ctx, log):
        self.lib = lib
        self.ctx = ctx
        self.log = log
        self.handle = None
        self.iface_num = None
        self.ep_out = None
        self.ep_in = None

    def open_and_init(self, timeout_s: float = 8.0):
        deadline = time.monotonic() + timeout_s
        last_err = None
        while time.monotonic() < deadline:
            handle = self.lib.libusb_open_device_with_vid_pid(self.ctx, VENDOR_ID, PRODUCT_ID)
            if handle:
                rc = usb_get_status(self.lib, handle, timeout_ms=500)
                if rc >= 0:
                    self.handle = handle
                    break
                last_err = f"GET_STATUS={err_str(rc)}"
                self.lib.libusb_close(handle)
            else:
                last_err = "device not present yet"
            time.sleep(0.1)

        if not self.handle:
            raise TimeoutError(
                f"Timed out waiting for 0x{VENDOR_ID:04X}:0x{PRODUCT_ID:04X} ({last_err})"
            )

        dev = self.lib.libusb_get_device(self.handle)
        self.iface_num, alt_num, self.ep_out, self.ep_in = find_bulk_interface(self.lib, dev)
        self.log(
            f"Opened 0x{VENDOR_ID:04X}:0x{PRODUCT_ID:04X} -> iface={self.iface_num} (alt {alt_num}), "
            f"OUT=0x{self.ep_out:02X}, IN=0x{self.ep_in:02X}"
        )

        kdrv = self.lib.libusb_kernel_driver_active(self.handle, self.iface_num)
        if kdrv == 1:
            rc = self.lib.libusb_detach_kernel_driver(self.handle, self.iface_num)
            if rc != LIBUSB_SUCCESS:
                raise RuntimeError(f"libusb_detach_kernel_driver failed: {err_str(rc)}")
            self.log(f"Detached kernel driver from interface {self.iface_num}.")

        rc = self.lib.libusb_claim_interface(self.handle, self.iface_num)
        if rc != LIBUSB_SUCCESS:
            raise RuntimeError(f"libusb_claim_interface failed: {err_str(rc)}")

        # Drain any stale Bulk IN bytes (100 ms timeout)
        drained = 0
        while True:
            _, rc = bulk_read(self.lib, self.handle, self.ep_in, CHUNK_SIZE, timeout_ms=100)
            if rc == LIBUSB_ERROR_TIMEOUT:
                break
            drained += 1
        self.log(f"Claimed interface {self.iface_num}; drained {drained} stale Bulk IN chunk(s).")

        # Match driver_51x0.py:init_device(): nop() -> enable_chip(True) -> nop()
        send_cmd(
            self.lib,
            self.handle,
            self.ep_out,
            self.ep_in,
            CMD_NOP,
            b"\x00\x00\x00\x00",
            expect_reply=False,
            checksum=False,
            timeout_ms=100,
            ignore_ack_timeout=True,
        )
        send_cmd(
            self.lib,
            self.handle,
            self.ep_out,
            self.ep_in,
            CMD_ENABLE_CHIP,
            b"\x01\x00",
            expect_reply=False,
            checksum=True,
            timeout_ms=1500,
        )
        send_cmd(
            self.lib,
            self.handle,
            self.ep_out,
            self.ep_in,
            CMD_NOP,
            b"\x00\x00\x00\x00",
            expect_reply=False,
            checksum=False,
            timeout_ms=100,
            ignore_ack_timeout=True,
        )
        self.log("Completed init_device sequence: nop -> enable_chip(True) -> nop.")

    def wait_disconnect_and_close(self, timeout_s: float = 6.0):
        if not self.handle:
            return
        deadline = time.monotonic() + timeout_s
        disconnected = False
        while time.monotonic() < deadline:
            rc = usb_get_status(self.lib, self.handle, timeout_ms=500)
            if rc in (LIBUSB_ERROR_IO, LIBUSB_ERROR_NO_DEVICE, LIBUSB_ERROR_PIPE) or (
                rc < 0 and rc != LIBUSB_ERROR_TIMEOUT
            ):
                disconnected = True
                self.log(f"USB device disconnected ({err_str(rc)}).")
                break
            time.sleep(0.05)

        self.close(ignore_release_errors=True)
        if not disconnected:
            raise TimeoutError("Device did not disconnect within timeout")
        # Brief settle pause before polling for re-enumeration
        time.sleep(0.25)

    def close(self, ignore_release_errors: bool = False):
        if not self.handle:
            return
        if self.iface_num is not None:
            rc = self.lib.libusb_release_interface(self.handle, self.iface_num)
            if rc != LIBUSB_SUCCESS and not ignore_release_errors:
                self.log(f"Warning: release_interface({self.iface_num}) -> {err_str(rc)}")
        self.lib.libusb_close(self.handle)
        self.handle = None
        self.iface_num = None

    def firmware_version(self) -> str:
        raw = send_cmd(
            self.lib, self.handle, self.ep_out, self.ep_in, CMD_FIRMWARE_VERSION, b"\x00\x00"
        )
        return raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")

    def query_mcu_state(self) -> bytes:
        return send_cmd(
            self.lib, self.handle, self.ep_out, self.ep_in, CMD_QUERY_MCU_STATE, b"\x55"
        )

    def preset_psk_read(self) -> tuple[int, bytes]:
        req = struct.pack("<II", PSK_READ_FLAGS, 0)
        reply = send_cmd(
            self.lib, self.handle, self.ep_out, self.ep_in, CMD_PRESET_PSK_READ, req
        )
        if len(reply) < 9:
            raise ValueError(f"preset_psk_read reply too short ({len(reply)}B)")
        status = reply[0]
        flags, psk_len = struct.unpack("<II", reply[1:9])
        if status != 0x00 or len(reply) < 9 + psk_len:
            raise ValueError(
                f"preset_psk_read failed: status=0x{status:02X}, flags=0x{flags:08X}, psk_len={psk_len}"
            )
        return flags, reply[9 : 9 + psk_len]

    def preset_psk_write(self):
        payload = struct.pack("<II", PSK_WRITE_FLAGS, len(PSK_WHITE_BOX)) + PSK_WHITE_BOX
        reply = send_cmd(
            self.lib, self.handle, self.ep_out, self.ep_in, CMD_PRESET_PSK_WRITE, payload
        )
        if len(reply) < 1 or reply[0] != 0x00:
            raise RuntimeError(
                f"preset_psk_write failed (reply={reply.hex(' ') if reply else '<empty>'})"
            )

    def mcu_erase_app(self):
        # driver_51x0.py: device.mcu_erase_app(0, False)
        send_cmd(
            self.lib,
            self.handle,
            self.ep_out,
            self.ep_in,
            CMD_MCU_ERASE_APP,
            b"\x00\x00",
            expect_reply=False,
        )

    def write_firmware_chunk(self, offset: int, chunk: bytes):
        payload = struct.pack("<II", offset, len(chunk)) + chunk
        reply = send_cmd(
            self.lib,
            self.handle,
            self.ep_out,
            self.ep_in,
            CMD_WRITE_FIRMWARE,
            payload,
            timeout_ms=3000,
        )
        if len(reply) < 1 or reply[0] != 0x01:
            raise RuntimeError(
                f"write_firmware failed at offset {offset} (reply={reply.hex(' ') if reply else '<empty>'})"
            )

    def check_firmware(self, length: int, crc: int):
        payload = struct.pack("<III", 0, length, crc)
        reply = send_cmd(
            self.lib,
            self.handle,
            self.ep_out,
            self.ep_in,
            CMD_CHECK_FIRMWARE,
            payload,
            timeout_ms=5000,
        )
        if len(reply) < 1 or reply[0] != 0x01:
            raise RuntimeError(
                f"check_firmware failed (reply={reply.hex(' ') if reply else '<empty>'})"
            )

    def soft_reset_mcu(self):
        # driver_51x0.py: device.reset(False, True, 20) -> byte0 = 0x02, byte1 = 20
        send_cmd(
            self.lib,
            self.handle,
            self.ep_out,
            self.ep_in,
            CMD_RESET,
            b"\x02\x14",
            expect_reply=False,
        )


def dry_run_encode() -> int:
    """Validate CRC-32-MPEG test vector and packet encoding for all allowlisted opcodes."""
    test_crc = crc32_mpeg(b"123456789")
    assert test_crc == 0x0376E6E7, f"CRC-32-MPEG mismatch: 0x{test_crc:08X}"
    print(f"CRC-32-MPEG(\"123456789\") = 0x{test_crc:08X} (PASS)")

    samples = [
        ("nop", CMD_NOP, b"\x00\x00\x00\x00", False),
        ("enable_chip", CMD_ENABLE_CHIP, b"\x01\x00", True),
        ("firmware_version", CMD_FIRMWARE_VERSION, b"\x00\x00", True),
        ("query_mcu_state", CMD_QUERY_MCU_STATE, b"\x55", True),
        ("mcu_erase_app", CMD_MCU_ERASE_APP, b"\x00\x00", True),
        ("preset_psk_read", CMD_PRESET_PSK_READ, struct.pack("<II", PSK_READ_FLAGS, 0), True),
        ("preset_psk_write", CMD_PRESET_PSK_WRITE, struct.pack("<II", PSK_WRITE_FLAGS, len(PSK_WHITE_BOX)) + PSK_WHITE_BOX, True),
        ("write_firmware(1008B)", CMD_WRITE_FIRMWARE, struct.pack("<II", 0, FW_CHUNK_SIZE) + b"\xAA" * FW_CHUNK_SIZE, True),
        ("check_firmware", CMD_CHECK_FIRMWARE, struct.pack("<III", 0, 65536, test_crc), True),
        ("reset(False,True,20)", CMD_RESET, b"\x02\x14", True),
    ]
    for name, cmd, data, csum in samples:
        pkt = encode_command(cmd, data, checksum=csum)
        outer_len = struct.unpack("<H", pkt[1:3])[0]
        assert len(pkt) % CHUNK_SIZE == 0
        assert (sum(pkt[:3]) & 0xFF) == pkt[3]
        print(f"  {name:24s} -> cmd=0x{cmd:02X}, tx_bytes={len(pkt):4d}, outer_len={outer_len:4d}, hdr={pkt[:4].hex(' ')}, inner_head={pkt[4:12].hex(' ')}")

    try:
        encode_command(0xD0, b"")
        raise AssertionError("Non-allowlisted command 0xD0 should have failed")
    except ValueError as exc:
        print(f"Allowlist rejection check (0xD0): {exc}")
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--dry-run-encode":
        return dry_run_encode()

    if os.geteuid() != 0:
        print(f"Please run with sudo: sudo {sys.argv[0]}", file=sys.stderr)
        return 1

    script_dir = os.path.dirname(os.path.abspath(__file__))
    fw_path = os.path.join(
        script_dir, "firmware", "51x0", f"{TARGET_FIRMWARE}.bin"
    )
    log_path = os.path.join(script_dir, "provision_5110_iap.log")
    log_lines = []

    def log(msg: str):
        print(msg)
        log_lines.append(msg)

    lib = None
    ctx = ctypes.c_void_p()
    dev = None

    try:
        log(f"=== Goodix 27c6:5110 IAP Provisioning ({datetime.datetime.now(datetime.timezone.utc).isoformat()}) ===")

        # 1. Pre-flight check on firmware binary BEFORE touching USB
        if not os.path.isfile(fw_path):
            raise RuntimeError(
                f"Aborting before USB open: firmware file missing at {fw_path}. Run ./fetch_firmware.sh first."
            )
        with open(fw_path, "rb") as fh:
            firmware = fh.read()
        fw_len = len(firmware)
        if fw_len < MIN_FW_SIZE or fw_len > MAX_FW_SIZE:
            raise RuntimeError(
                f"Aborting before USB open: unexpected firmware size {fw_len} bytes (expected {MIN_FW_SIZE}..{MAX_FW_SIZE})."
            )
        fw_sha256 = hashlib.sha256(firmware).hexdigest()
        fw_crc = crc32_mpeg(firmware)
        log(f"Verified local firmware: {fw_path}")
        log(f"  Size:        {fw_len} bytes")
        log(f"  SHA-256:     {fw_sha256}")
        log(f"  CRC-32-MPEG: 0x{fw_crc:08X}")

        # 2. Initialize libusb and open sensor
        lib = load_libusb()
        rc = lib.libusb_init(ctypes.byref(ctx))
        if rc != LIBUSB_SUCCESS:
            raise RuntimeError(f"libusb_init failed: {err_str(rc)}")

        dev = GoodixUSB(lib, ctx, log)
        dev.open_and_init(timeout_s=8.0)

        fw_ver = dev.firmware_version()
        flags, psk_hash = dev.preset_psk_read()
        mcu_state = dev.query_mcu_state()
        log(f"Initial state:")
        log(f"  firmware_version: {fw_ver!r}")
        log(f"  MCU state:        {mcu_state.hex(' ')}")
        log(f"  PSK flags:        0x{flags:08X}")
        log(f"  PMK_HASH:         {psk_hash.hex()}")
        log(f"  Zero-PSK match:   {psk_hash == PMK_HASH}")

        if fw_ver == TARGET_FIRMWARE and psk_hash == PMK_HASH:
            log("\nAlready running target firmware with valid zero-PSK; nothing to do.")
            return 0

        # 3. If running APP firmware, erase APP to enter MILAN_ST411SEC_IAP_12101
        if fw_ver.startswith(APP_FW_PREFIX):
            log(f"\nSending mcu_erase_app(0, False) to transition from {fw_ver!r} to {IAP_FIRMWARE!r}...")
            dev.mcu_erase_app()
            dev.wait_disconnect_and_close(timeout_s=6.0)
            dev.open_and_init(timeout_s=8.0)
            fw_ver = dev.firmware_version()
            log(f"Post-erase firmware_version: {fw_ver!r}")

        if fw_ver != IAP_FIRMWARE:
            raise RuntimeError(
                f"Expected IAP firmware {IAP_FIRMWARE!r}, got {fw_ver!r}; aborting safely."
            )

        # 4. Write PSK_WHITE_BOX and verify BEFORE flashing APP firmware
        flags_iap, psk_iap = dev.preset_psk_read()
        log(f"\nIn IAP mode: flags=0x{flags_iap:08X}, PMK_HASH={psk_iap.hex()}")
        if psk_iap != PMK_HASH:
            log("Writing 96-byte PSK_WHITE_BOX via preset_psk_write(0xE0)...")
            dev.preset_psk_write()
            flags_chk, psk_chk = dev.preset_psk_read()
            log(f"Post-write preset_psk_read: flags=0x{flags_chk:08X}, PMK_HASH={psk_chk.hex()}")
            if flags_chk != PSK_READ_FLAGS or psk_chk != PMK_HASH:
                raise RuntimeError(
                    f"Aborting before flash: post-write PMK_HASH {psk_chk.hex()} != expected {PMK_HASH.hex()}"
                )
            log("Zero-PSK verified in IAP mode!")
        else:
            log("Zero-PSK already set in IAP mode.")

        # 5. Flash GF_ST411SEC_APP_12117.bin in 1008-byte chunks
        total_chunks = (fw_len + FW_CHUNK_SIZE - 1) // FW_CHUNK_SIZE
        log(f"\nFlashing {fw_len} bytes in {total_chunks} chunks ({FW_CHUNK_SIZE}B/chunk)...")
        for idx, off in enumerate(range(0, fw_len, FW_CHUNK_SIZE), start=1):
            chunk = firmware[off : off + FW_CHUNK_SIZE]
            dev.write_firmware_chunk(off, chunk)
            if idx == 1 or idx == total_chunks or idx % 16 == 0:
                log(f"  Flashed chunk {idx}/{total_chunks} (offset={off}, len={len(chunk)}) -> OK")

        log(f"Verifying firmware checksum via check_firmware(0, {fw_len}, 0x{fw_crc:08X})...")
        dev.check_firmware(fw_len, fw_crc)
        log("check_firmware passed (0x01)!")

        # 6. Soft-reset MCU back to APP mode and verify final state
        log("Sending soft reset(False, True, 20) (0xA2) to boot APP firmware...")
        dev.soft_reset_mcu()
        dev.wait_disconnect_and_close(timeout_s=6.0)
        dev.open_and_init(timeout_s=8.0)

        final_fw = dev.firmware_version()
        final_flags, final_psk = dev.preset_psk_read()
        final_mcu = dev.query_mcu_state()
        log("\nFinal verified sensor state:")
        log(f"  firmware_version: {final_fw!r}")
        log(f"  MCU state:        {final_mcu.hex(' ')}")
        log(f"  PSK flags:        0x{final_flags:08X}")
        log(f"  PMK_HASH:         {final_psk.hex()}")
        log(f"  Zero-PSK match:   {final_psk == PMK_HASH}")

        if final_fw != TARGET_FIRMWARE or final_psk != PMK_HASH:
            raise RuntimeError(
                f"Final verification mismatch: fw={final_fw!r}, psk={final_psk.hex()}"
            )

        log("\nSUCCESS: Sensor flashed to GF_ST411SEC_APP_12117 with zero-PSK verified!")
        return 0

    except Exception as exc:
        log(f"\n[ERROR] {exc}")
        return 1
    finally:
        if dev is not None:
            dev.close(ignore_release_errors=True)
            log("\nClosed USB device handle.")
        if lib is not None and ctx:
            lib.libusb_exit(ctx)
            log("Exited libusb context.")

        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(log_lines) + "\n")

        sudo_uid = os.environ.get("SUDO_UID")
        sudo_gid = os.environ.get("SUDO_GID")
        if sudo_uid is not None and sudo_gid is not None:
            os.chown(log_path, int(sudo_uid), int(sudo_gid))
        print(f"Log saved to: {log_path}")


if __name__ == "__main__":
    sys.exit(main())
