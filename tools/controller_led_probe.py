#!/usr/bin/env python3
"""Probe the Steam Controller's RGB LED colour commands through an OpenPuck.

The firmware has two candidate feature-01 command ids that were never
verified: 0xE9 (GET_LED_COLOR) and 0xC5 (SET_LED_COLOR). This script asks the
controller for its LED colour so we can learn whether 0xE9 is real and what
its payload looks like, before anything is written to the controller.

Setup: OpenPuck in Steam mode (mode 0), controller connected (LED white),
Steam QUIT (it holds the device open and floods the same channel). Then:

    uv run --no-project --with hid tools/controller_led_probe.py

(macOS/Homebrew: prefix with DYLD_LIBRARY_PATH=/opt/homebrew/lib if hidapi
isn't found.)

Optional, only after the read looks sane:

    ... controller_led_probe.py --set 255 0 0     # try 0xC5 with R G B
    ... controller_led_probe.py --raw c5 ff 00 00 # send arbitrary payload

A write to an unknown command id can in principle do something other than
what its name suggests; the read alone is harmless.
"""
import argparse
import sys
import time

import hid

# hidapi on macOS seizes devices by default, and seizing one that carries a
# keyboard collection (every puck slot does) fails with "not permitted".
try:
    hid.hidapi.hid_darwin_set_open_exclusive(0)
except AttributeError:
    pass

VALVE = 0x28DE
PUCK_PIDS = (0x1304, 0x1305)
GET_ATTRIBUTES = 0x83
GET_LED_COLOR = 0xE9
SET_LED_COLOR = 0xC5


def puck_interfaces():
    seen = set()
    for pid in PUCK_PIDS:
        for d in hid.enumerate(VALVE, pid):
            # each puck slot is one HID interface; the feature channel lives
            # on its vendor (0xFF00) collection
            if d.get("usage_page") not in (0xFF00, 0, None):
                continue
            key = (d["interface_number"], d["path"])
            if key in seen:
                continue
            seen.add(key)
            yield d


def send(dev, cmd, payload=b""):
    frame = bytes([0x01, cmd, len(payload)]) + bytes(payload)
    dev.send_feature_report(frame.ljust(64, b"\x00"))


def query(dev, cmd, payload=b"", timeout=1.5):
    """Relay a query and wait for the controller's real answer.

    The puck stalls GET while the RF reply is outstanding, so retry until it
    returns a frame echoing our command id.
    """
    send(dev, cmd, payload)
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.03)
        try:
            r = bytes(dev.get_feature_report(0x01, 64))
        except hid.HIDException:
            continue
        # hidapi keeps the report id in byte 0
        if len(r) >= 3 and r[1] == cmd:
            n = r[2]
            return r[3 : 3 + n]
    return None


# 0xC5 clamps each byte to 200; "restore" is what a fresh controller reported
PRESETS = {
    "red": b"\xc8\x00\x00\x00",
    "green": b"\x00\xc8\x00\x00",
    "blue": b"\x00\x00\xc8\x00",
    "fourth": b"\x00\x00\x00\xc8",
    "restore": b"\x00\x00\x00\x00",
}


def fmt(b):
    return " ".join(f"{x:02X}" for x in b)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--color", choices=sorted(PRESETS),
                    help="write a preset 4-byte value with 0xC5")
    ap.add_argument("--set", nargs=3, type=int, metavar=("R", "G", "B"))
    ap.add_argument("--raw", nargs="+", metavar="HEX",
                    help="cmd byte then payload bytes, hex")
    ap.add_argument("--query", nargs="+", metavar="HEX",
                    help="relayed query (cmd must be in the firmware's "
                    "relayQuery list, e.g. 89 / ed), print the answer")
    args = ap.parse_args()

    ifaces = list(puck_interfaces())
    if not ifaces:
        sys.exit("no OpenPuck in Steam mode found (28DE:1304/1305). "
                 "Is it in mode 0 and is Steam quit?")

    for info in ifaces:
        slot = info["interface_number"]
        try:
            dev = hid.Device(path=info["path"])
        except hid.HIDException as e:
            print(f"slot {slot}: can't open ({e})")
            continue
        with dev:
            # A known-good query first: proves the relay path works, so a
            # silent 0xE9 means the command, not the plumbing.
            # an empty answer is the puck echoing our own request back,
            # which is what an unlinked slot does
            attrs = query(dev, GET_ATTRIBUTES)
            if not attrs:
                print(f"slot {slot}: no controller answering")
                continue
            print(f"slot {slot}: controller linked "
                  f"(0x83 attrs ok, {len(attrs)} B)")

            if args.color:
                send(dev, SET_LED_COLOR, PRESETS[args.color])
                print(f"  sent 0xC5 {args.color}: "
                      f"{fmt(PRESETS[args.color])}")
                time.sleep(0.3)
            elif args.raw:
                b = bytes(int(x, 16) for x in args.raw)
                send(dev, b[0], b[1:])
                print(f"  sent 0x{b[0]:02X}: {fmt(b[1:])}")
                time.sleep(0.3)
            elif args.set:
                # GET answers 4 bytes, so SET most likely takes 4 too
                send(dev, SET_LED_COLOR, bytes(args.set) + b"\xff")
                print(f"  sent 0xC5 SET_LED_COLOR {args.set}")
                time.sleep(0.3)

            if args.query:
                b = bytes(int(x, 16) for x in args.query)
                r = query(dev, b[0], b[1:])
                print(f"  0x{b[0]:02X} {fmt(b[1:])} -> "
                      f"{fmt(r) if r else 'no answer'}")

            led = query(dev, GET_LED_COLOR)
            if not led:
                print("  0xE9 GET_LED_COLOR: no answer "
                      "(likely not a real command)")
            else:
                print(f"  0xE9 GET_LED_COLOR -> {len(led)} B: {fmt(led)}")


if __name__ == "__main__":
    main()
