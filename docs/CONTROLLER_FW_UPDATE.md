# Steam Controller firmware update protocol

Recovered statically from Steam's own updater,
`Steam/.../bin/hardwareupdater/hardwareupdater.macos.arm`, which is a
PyInstaller-frozen Python 3.13 program. Its `hardwareupdater.py` was extracted
from the embedded CArchive and read as bytecode — never executed. Nothing here
has been exercised against hardware.

Names below are the updater's own.

## Device roles

The updater knows seven device types across two classes:

| Type | Value | Class |
|---|---|---|
| `Triton_BL` | 0 | Triton (controller) |
| `Proteus_BL` | 1 | Proteus (puck) |
| `Triton_USB` | 2 | Triton |
| `Triton_BLE` | 3 | Triton |
| `Triton_ESB` | 4 | Triton |
| `Proteus_USB` | 5 | Proteus |
| `Nereid_USB` | 6 | — |

"Triton" is the controller, "Proteus" the puck. `_BL` is bootloader mode.
`MIN_HW_ID = 68` gates which hardware revisions are updateable.

## Containers

| Constant | Value |
|---|---|
| `TRITON_FIRMWARE_HEADER_MAGIC` | `0xD2D86467` |
| `PROTEUS_FIRMWARE_HEADER_MAGIC` | `0x2E795631` (`"1Vy."`) |
| `PROVISIONING_MAGIC` | `0xAC32A429` |
| `MSG_PROVISION_MAGIC` | `0xE86DA4C7` |

The 32-byte header is `<3I` — magic, payload length, CRC32 of the payload —
then 20 bytes of zero padding. Filenames are `IBEX_FW_{ts}.fw` and
`PROTEUS_FW_{ts}.fw`, where `ts` is the build timestamp; `hardwareupdater.cfg`
names the current and minimum-required timestamps.

`sanity_check_metadata()` checks only the magic, and it runs **on the host**.

## Entering the bootloader

`reboot_to_BL()` sends a 64-byte HID **feature report** of `01 90` or `02 90`
(report id by `bcd_version` / device class), padded by `pad_hid_fr()`. `0x90` is
`ID_REBOOT_TO_BOOTLOADER`, already in `steam_commands.h`. The updater then waits
4 seconds for the device to come back.

## Bootloader transport

Not HID: in bootloader mode the device exposes a **USB CDC serial port**, found
by scanning `serial.tools.list_ports.comports()` for

| Class | Hardware id |
|---|---|
| Triton (controller) | `VID:PID=28DE:1005` |
| Proteus (puck) | `VID:PID=28DE:1007` |

matched against the target serial number.

### Framing

Byte-stuffed, `SOF … EOF`:

| Byte | Value |
|---|---|
| `SOF_BYTE` | `0xAD` |
| `ESCAPE_BYTE` | `0xAC` |
| `EOF_BYTE` | `0xAE` |

`encode_msg()` emits `SOF`, then for each payload byte: `0xAC` → `AC 00`,
`0xAD` → `AC 01`, `0xAE` → `AC 02`, anything else verbatim; then `EOF`.
`decode_msg()` reverses it. Replies are read with `read_until(EOF_BYTE)`.

### Messages

Each message starts with a little-endian `uint16` id:

| Message | Id |
|---|---|
| `MESSAGE_INFO` | `0x1233` |
| `MESSAGE_FW_BEGIN` | `0x1234` |
| `MESSAGE_FW_DATA` | `0x1235` |
| `MESSAGE_FW_END` | `0x1236` |
| `MESSAGE_RESET` | `0x1237` |
| `MESSAGE_PROVISION` | `0x1238` |

`send_msg_and_expect_ack()` requires a decoded reply of exactly one byte equal
to `RSP_ACK` (`0x00`), and aborts otherwise.

`MESSAGE_INFO` replies with `<II16s16s` — two words then the PCBA serial and
unit serial as 16-byte strings, validated against `PROVISIONING_MAGIC`. It
writes nothing, so it is the one message that exercises the whole transport
(port discovery, framing, ACK) without touching flash.

### Flashing sequence

```
fw        = open(file,'rb').read()
fwmetadata = fw[:32]          # header, checked host-side for magic
fwdata     = fw[32:]          # raw image, this is all the device receives
sanity_check_metadata(fwmetadata)

send <H  MESSAGE_FW_BEGIN                      # "ERASING"
while fwdata:                                  # "PROGRAMMING"
    chunk = fwdata[:32768]                     # 32 KiB
    send <HH MESSAGE_FW_DATA, len(chunk) + chunk
    fwdata = fwdata[32768:]
send <H  MESSAGE_FW_END
send <H  MESSAGE_RESET                         # "RESETTING"
```

Every step waits for an ACK.

## What this means for custom firmware

**No authentication anywhere in the path.** There is no signature in the
container, none appended to the payload, and no key, hash or signing step in
the updater. More conclusively: the host **strips the 32-byte header** and
transmits only raw image bytes, so the CRC32 never reaches the device. The
bootloader therefore cannot be verifying a signature *or* a checksum of what
it is given — there is nothing to verify against.

So a self-built or patched image is deliverable in principle: repack with
`tools/fw_repack.py` (which fixes the CRC the host checks), then drive the
sequence above.

Caveats that remain:

- **The bootloader itself is unread.** It lives below the payload's `0x8000`
  load address and Valve does not ship it, so its own behaviour — bounds
  checks, a version floor, recovery on a bad image — is unknown.
- **Nothing here is hardware-tested.** This is a static reading of the
  updater, and a mistake in the sequence is applied to a device mid-erase.
- **Recovery is unproven.** The bootloader is not overwritten by an app
  update, so Steam's updater should be able to reflash a bad image, but that
  has not been demonstrated.

Valve's own updater also exposes `--show-all-devices` (read-only),
`--check-for-updates`, `--update-all`, `--update-by-serial SERNUM`,
`--prep-by-serial SERNUM` and `--reboot-by-serial SERNUM`, which are the
safest way to enumerate devices or move one in and out of bootloader mode.
