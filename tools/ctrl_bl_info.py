#!/usr/bin/env python3
"""Read-only client for the Steam Controller / puck bootloader.

Exercises the update transport documented in docs/CONTROLLER_FW_UPDATE.md --
port discovery, SOF/EOF byte stuffing, ACK handling -- using MESSAGE_INFO,
which returns the board and unit serials and writes nothing.

This tool CANNOT flash. FW_BEGIN / FW_DATA / FW_END / PROVISION are
deliberately not implemented, so a mistake here cannot erase or program the
device. The only state change it can make is entering or leaving bootloader
mode, and entering it requires an explicit --enter-bl.

    uv run --no-project --with pyserial --with hid tools/ctrl_bl_info.py list
    uv run ... tools/ctrl_bl_info.py info
    uv run ... tools/ctrl_bl_info.py info --enter-bl --serial <SN>
    uv run ... tools/ctrl_bl_info.py reset

(macOS/Homebrew: prefix with DYLD_LIBRARY_PATH=/opt/homebrew/lib if hidapi
isn't found.)

Valve's own updater has read-only `--show-all-devices`, plus
`--prep-by-serial` / `--reboot-by-serial` to move a device in and out of the
bootloader. Prefer those if you only want to look around.
"""
import argparse
import struct
import sys
import time

VALVE = 0x28DE
# App-mode HID product ids the updater scans, on the vendor collection.
APP_PIDS = (0x1302, 0x1303, 0x1304, 0x1305)
VENDOR_USAGE_PAGE = 0xFF00
VENDOR_USAGE = 0x01

# Bootloader-mode USB CDC hardware ids, as pyserial formats them.
BL_HWIDS = {
    "VID:PID=28DE:1005": "Triton (controller) bootloader",
    "VID:PID=28DE:1007": "Proteus (puck) bootloader",
}

SOF = 0xAD
ESCAPE = 0xAC
EOF = 0xAE

MESSAGE_INFO = 0x1233
MESSAGE_RESET = 0x1237
CMD_REBOOT_TO_BL = 0x90
HID_LEN = 64
RSP_ACK = 0x00

PROVISIONING_MAGIC = 0xAC32A429
INFO_RSP_LEN = 164
# The provisioning struct sits at this offset in the INFO reply; the bytes
# before it are not understood, so they get dumped verbatim instead.
INFO_PROV_OFF = 36


def encode_msg(payload):
    """SOF, byte-stuffed payload, EOF."""
    out = bytearray([SOF])
    for b in payload:
        if b == ESCAPE:
            out += bytes([ESCAPE, 0x00])
        elif b == SOF:
            out += bytes([ESCAPE, 0x01])
        elif b == EOF:
            out += bytes([ESCAPE, 0x02])
        else:
            out.append(b)
    out.append(EOF)
    return bytes(out)


def decode_msg(frame):
    """Inverse of encode_msg: an escaped byte decodes to byte + ESCAPE."""
    sof = frame.index(bytes([SOF]))
    eof = frame.index(bytes([EOF]), sof + 1)
    out = bytearray()
    escaped = False
    for c in frame[sof + 1:eof]:
        if escaped:
            out.append((c + ESCAPE) & 0xFF)
            escaped = False
        elif c == ESCAPE:
            escaped = True
        else:
            out.append(c)
    return bytes(out)


def transact(ser, payload, label):
    """Send one message and return the decoded reply."""
    ser.reset_input_buffer()
    ser.write(encode_msg(payload))
    raw = ser.read_until(bytes([EOF]))
    if not raw or bytes([EOF]) not in raw:
        sys.exit(f"{label}: no framed reply (timeout). "
                 "Is the device actually in bootloader mode?")
    rsp = decode_msg(raw)
    if not rsp:
        sys.exit(f"{label}: empty reply")
    if rsp[0] != RSP_ACK:
        print(f"   note: first byte is {rsp[0]:#04x}, not ACK "
              f"({RSP_ACK:#04x})")
    return rsp


def find_bl_ports():
    from serial.tools import list_ports
    out = []
    for p in list_ports.comports():
        hwid = (p.hwid or "").upper()
        for key, desc in BL_HWIDS.items():
            if key in hwid:
                out.append((p.device, desc, p.serial_number))
    return out


def open_bl(port):
    import serial
    # No baud rate: this is USB CDC, where it is ignored. The updater retries
    # the open because the port takes a moment to appear after the reboot.
    last = None
    for _ in range(10):
        try:
            return serial.Serial(port, timeout=5)
        except serial.SerialException as e:
            last = e
            time.sleep(1)
    sys.exit(f"couldn't open bootloader port {port}: {last}")


def hid_open_shared():
    """hidapi seizes devices by default on macOS, which fails on anything
    carrying a keyboard collection."""
    import hid
    try:
        hid.hidapi.hid_darwin_set_open_exclusive(0)
    except AttributeError:
        pass
    return hid


def cmd_list(args):
    hid = hid_open_shared()
    print("App-mode HID devices (Valve vendor collection):")
    found = False
    for pid in APP_PIDS:
        for d in hid.enumerate(VALVE, pid):
            if d.get("usage_page") != VENDOR_USAGE_PAGE:
                continue
            if d.get("usage") != VENDOR_USAGE:
                continue
            found = True
            print(f"   {VALVE:04X}:{pid:04X} if{d['interface_number']} "
                  f"serial={d.get('serial_number')!r} "
                  f"bcd={d.get('release_number'):#06x}")
    if not found:
        print("   (none)")
        print("   Nothing on Valve's VID. A puck in an emulated mode "
              "enumerates under")
        print("   that console's VID instead (e.g. 045E Xbox), so switch it "
              "to Steam")
        print("   mode -- or, for bootloader work, connect the controller "
              "directly by USB.")

    print("\nBootloader-mode serial ports:")
    ports = find_bl_ports()
    if not ports:
        print("   (none -- nothing is in bootloader mode)")
    for dev, desc, sn in ports:
        print(f"   {dev}  {desc}  serial={sn!r}")


def enter_bl(args):
    """Send ID_REBOOT_TO_BOOTLOADER (0x90) to an app-mode device."""
    hid = hid_open_shared()
    targets = []
    for pid in APP_PIDS:
        for d in hid.enumerate(VALVE, pid):
            if d.get("usage_page") != VENDOR_USAGE_PAGE:
                continue
            if d.get("usage") != VENDOR_USAGE:
                continue
            if args.serial and d.get("serial_number") != args.serial:
                continue
            targets.append(d)
    if not targets:
        sys.exit("no matching app-mode device found (use `list` to see them)")
    if len(targets) > 1 and not args.serial:
        for d in targets:
            print(f"   candidate: {d['product_id']:#06x} "
                  f"serial={d.get('serial_number')!r}")
        sys.exit("more than one candidate; pass --serial to choose")

    d = targets[0]
    dev = hid.Device(path=d["path"])
    with dev:
        # The updater picks the report id from bcd_version / device class; try
        # 2 then 1 and report which was accepted.
        for rid in (2, 1):
            frame = bytes([rid, CMD_REBOOT_TO_BL]).ljust(HID_LEN, b"\0")
            try:
                dev.send_feature_report(frame)
                print(f"   sent reboot-to-bootloader (report id {rid})")
                break
            except Exception as e:
                print(f"   report id {rid} rejected ({e})")
        else:
            sys.exit("device refused the reboot request")
    print("   waiting 4 s for the bootloader to enumerate...")
    time.sleep(4)


def cmd_info(args):
    if args.enter_bl:
        enter_bl(args)

    ports = find_bl_ports()
    if args.port:
        ports = [(args.port, "(given on the command line)", None)]
    if not ports:
        sys.exit("nothing in bootloader mode. Put the device in bootloader "
                 "mode first (--enter-bl, or Valve's --prep-by-serial).")
    if len(ports) > 1:
        for dev, desc, sn in ports:
            print(f"   candidate: {dev} {desc} serial={sn!r}")
        sys.exit("more than one bootloader port; pass --port to choose")

    port, desc, _ = ports[0]
    print(f"bootloader on {port}  [{desc}]")
    ser = open_bl(port)
    with ser:
        rsp = transact(ser, struct.pack("<H", MESSAGE_INFO), "INFO")
        print(f"   INFO reply: {len(rsp)} B "
              f"(updater expects {INFO_RSP_LEN})")
        if len(rsp) != INFO_RSP_LEN:
            print("   unexpected length -- dumping whole reply:")
            print(f"   {rsp.hex('-')}")
            return

        head = rsp[:INFO_PROV_OFF]
        print(f"   bytes 0..{INFO_PROV_OFF - 1} (purpose unknown): "
              f"{head.hex('-')}")

        prov = rsp[INFO_PROV_OFF:]
        magic, word1, pcba, unit = struct.unpack_from("<II16s16s", prov)
        print(f"   provisioning magic {magic:#010x} "
              f"{'OK' if magic == PROVISIONING_MAGIC else 'MISMATCH'}")
        print(f"   second word        {word1:#010x}")
        if magic != PROVISIONING_MAGIC:
            return
        for name, raw in (("PCBA serial", pcba), ("unit serial", unit)):
            try:
                txt = raw.decode("utf-8").split("\0")[0]
            except UnicodeDecodeError:
                txt = f"<undecodable> {raw.hex()}"
            print(f"   {name:18} {txt!r}")

        if args.reset_after:
            print("   sending RESET to leave the bootloader")
            transact(ser, struct.pack("<H", MESSAGE_RESET), "RESET")


def cmd_reset(args):
    ports = find_bl_ports()
    if args.port:
        ports = [(args.port, "(given on the command line)", None)]
    if not ports:
        sys.exit("nothing in bootloader mode")
    if len(ports) > 1:
        sys.exit("more than one bootloader port; pass --port to choose")
    port = ports[0][0]
    ser = open_bl(port)
    with ser:
        transact(ser, struct.pack("<H", MESSAGE_RESET), "RESET")
    print(f"   RESET sent on {port}; the device should return to app mode")


def main():
    ap = argparse.ArgumentParser(
        description="Read-only Steam Controller bootloader client "
                    "(cannot flash)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="show app-mode and bootloader devices")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("info", help="query MESSAGE_INFO (writes nothing)")
    p.add_argument("--enter-bl", action="store_true",
                   help="first reboot an app-mode device into its bootloader")
    p.add_argument("--serial", help="pick the device with this serial number")
    p.add_argument("--port", help="bootloader serial port, if auto-detection "
                                  "picks wrong")
    p.add_argument("--reset-after", action="store_true",
                   help="send RESET afterwards to return to app mode")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("reset", help="leave bootloader mode")
    p.add_argument("--port")
    p.set_defaults(func=cmd_reset)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
