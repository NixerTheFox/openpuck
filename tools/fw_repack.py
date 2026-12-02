#!/usr/bin/env python3
"""Unpack / repack Valve's Steam Controller firmware containers (IBEX/PROTEUS).

Steam ships controller ("IBEX") and puck ("PROTEUS") firmware under
  Steam/.../bin/hardwareupdater/{IBEX,PROTEUS}_FW_<build-ts>.fw

The container is 32 bytes, then the raw image:

    off size field
    0   4    magic 0xD2D86467
    4   4    payload length
    8    4   CRC32 of the payload
    12  20   zero padding

There is NO cryptographic signature -- not in the container and not appended
to the payload (its tail is a low-entropy address table, not a signature
blob). The only integrity value is that CRC32, so a modified payload can be
repacked into a container the host-side updater accepts.

That says nothing about what the CONTROLLER accepts: its bootloader lives
below the payload's 0x8000 load address and is not shipped here, so whether
it gates updates by some other means is untested. Flashing a repacked image
is therefore unverified and risks bricking the device -- this tool
deliberately only reads and writes files.

Usage:
  fw_repack.py info    <in.fw>...                 header + CRC check
  fw_repack.py unpack  <in.fw> <out.bin>          strip header, verify CRC
  fw_repack.py pack    <in.bin> <out.fw>          add header, compute CRC
  fw_repack.py verify  <in.fw>                    round-trip byte-identical?
  fw_repack.py patch   <in.fw> <out.fw> <addr=hex-bytes>...
                                                  patch at a LOAD address
"""
import struct
import sys
import zlib

# Same container layout for both devices, distinguished by a 4-char tag.
MAGICS = {
    0xD2D86467: "IBEX (controller)",
    0x2E795631: "PROTEUS (puck)",
}
HDR_LEN = 0x20
# The IBEX payload's vector table sits at this load address, recovered by
# brute-forcing the base that makes literal-pool constants resolve to known
# strings. The PROTEUS base was never established, so patching by address is
# refused for it rather than guessed.
LOAD_BASE = {0xD2D86467: 0x8000}


def unpack(blob):
    """Return (payload, crc_ok). Raises on a container we don't recognise."""
    if len(blob) < HDR_LEN:
        raise ValueError("shorter than a container header")
    magic, length, crc = struct.unpack_from("<III", blob, 0)
    if magic not in MAGICS:
        known = ", ".join(f"{m:#010x}" for m in MAGICS)
        raise ValueError(f"unknown magic {magic:#010x} (known: {known})")
    if HDR_LEN + length > len(blob):
        raise ValueError(f"length {length:#x} overruns the file")
    payload = blob[HDR_LEN:HDR_LEN + length]
    return payload, (zlib.crc32(payload) & 0xFFFFFFFF) == crc


def pack(payload, magic):
    hdr = struct.pack("<III", magic, len(payload),
                      zlib.crc32(payload) & 0xFFFFFFFF)
    return hdr + b"\0" * (HDR_LEN - len(hdr)) + payload


def cmd_info(paths):
    for p in paths:
        blob = open(p, "rb").read()
        magic, length, crc = struct.unpack_from("<III", blob, 0)
        pad = blob[12:HDR_LEN]
        try:
            payload, ok = unpack(blob)
        except ValueError as e:
            print(f"{p}: NOT a known container ({e})")
            continue
        print(f"{p}:")
        print(f"   magic    {magic:#010x}  {MAGICS[magic]}")
        print(f"   payload  {length:#x} ({length} B)")
        print(f"   crc32    {crc:#010x}  {'OK' if ok else 'MISMATCH'}")
        print(f"   padding  {'zero' if not any(pad) else pad.hex()}")
        print(f"   trailing {len(blob) - HDR_LEN - length} B after payload")
        sp, reset = struct.unpack_from("<II", payload, 0)
        base = LOAD_BASE.get(magic)
        bs = f"{base:#x}" if base is not None else "unknown"
        print(f"   vectors  SP={sp:#010x} reset={reset:#010x} "
              f"(load base {bs})")


def cmd_verify(path):
    blob = open(path, "rb").read()
    payload, ok = unpack(blob)
    if not ok:
        print(f"{path}: payload CRC MISMATCH -- refusing to trust it")
        return 1
    # Repacking an untouched payload must reproduce the original container
    # byte for byte, or our understanding of the format is wrong.
    magic = struct.unpack_from("<I", blob, 0)[0]
    again = pack(payload, magic)
    orig = blob[:HDR_LEN + len(payload)]
    if again == orig:
        extra = len(blob) - len(orig)
        note = f" (+{extra} B trailing preserved separately)" if extra else ""
        print(f"{path}: round-trip byte-identical{note}")
        return 0
    print(f"{path}: round-trip DIFFERS -- format not fully understood")
    for i, (a, b) in enumerate(zip(orig, again)):
        if a != b:
            print(f"   first difference at {i:#x}: {a:#04x} -> {b:#04x}")
            break
    return 1


def cmd_patch(src, dst, specs):
    blob = open(src, "rb").read()
    payload, ok = unpack(blob)
    if not ok:
        sys.exit("payload CRC mismatch; refusing to patch")
    magic = struct.unpack_from("<I", blob, 0)[0]
    base = LOAD_BASE.get(magic)
    if base is None:
        sys.exit(f"no known load base for {MAGICS[magic]}; refusing to "
                 "patch by address")
    buf = bytearray(payload)
    for spec in specs:
        addr_s, _, bytes_s = spec.partition("=")
        if not bytes_s:
            sys.exit(f"bad patch spec {spec!r}, want ADDR=HEXBYTES")
        addr = int(addr_s, 16)
        new = bytes.fromhex(bytes_s.replace(" ", ""))
        off = addr - base
        if off < 0 or off + len(new) > len(buf):
            sys.exit(f"address {addr:#x} outside the image")
        old = bytes(buf[off:off + len(new)])
        buf[off:off + len(new)] = new
        print(f"   {addr:#010x}: {old.hex()} -> {new.hex()}")
    out = pack(bytes(buf), magic)
    open(dst, "wb").write(out)
    print(f"wrote {dst} ({len(out)} B), crc32 recomputed")
    print("NOT verified on hardware -- see this file's header comment")


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "info":
        cmd_info(args)
    elif cmd == "unpack":
        payload, ok = unpack(open(args[0], "rb").read())
        if not ok:
            sys.exit("payload CRC mismatch")
        open(args[1], "wb").write(payload)
        print(f"wrote {args[1]} ({len(payload)} B), CRC verified")
    elif cmd == "pack":
        sys.exit("pack needs a device magic; use patch on a real .fw "
                 "instead so the tag is preserved")
        print(f"wrote {args[1]}")
    elif cmd == "verify":
        sys.exit(cmd_verify(args[0]))
    elif cmd == "patch":
        cmd_patch(args[0], args[1], args[2:])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
