# Getting Started

This guide walks you through connecting to your DMP panel, reading status, and sending commands.

## Core Concepts

Before diving in, here are a few key principles that shape how PyDMP works:

- **Single connection per panel**: PyDMP prevents multiple simultaneous connections to the same panel, protecting against state conflicts
- **Automatic rate limiting**: Commands are queued and sent one at a time with 0.3-second spacing to match panel expectations
- **Entity-based design**: Work with Areas (partitions), Zones (sensors), and Outputs (relays) rather than raw protocol strings

## Connect and Status

```python
from pydmp import DMPPanel

panel = DMPPanel()
await panel.connect(host="192.168.1.100", account="1", remote_key="YOURKEY")
snapshot = await panel.refresh()  # reads every area (?WA), zone (?WB), output (?WQ) and the system status (?WS)

areas = await panel.get_areas()  # List[Area]: every enabled area, state AreaState.ARMED or DISARMED
zones = await panel.get_zones()  # List[Zone]: every zone the panel lists
front = panel.zone(1)  # the one live Zone for number 1, updated in place by every refresh()
outs = list(panel.outputs.values())  # the Outputs refresh() read; get_outputs() would walk ?WQ again
```

The account may be given as `"1"` or `"00001"`: it is sent as 5 characters, right-justified, and the panel reads
a space as `0`.

## Arm/Disarm

```python
# One command arms or disarms every listed area
result = await panel.arm_areas([1, 2], bypass_faulted=True, force_arm=False, instant=True)
print(result.areas, result.bypassed, result.forced)  # ArmResult
await panel.disarm_areas([1, 2])
```

`arm_areas()` always sends three flags (bypass, force, instant). A refusal because of faulted zones raises
`DMPArmRefusedError` with `faulted_zones`; any other refusal raises a `DMPAreaError`.

## Zones and Outputs

```python
from pydmp import OutputState

await panel.bypass_zone(1)
await panel.restore_zone(1)

await panel.set_output(1, OutputState.PULSE)  # 3-digit output, "D01" door or "F05" favorite
await panel.output(1).pulse()  # the same through the live Output handle
await panel.silence_alarm()
```

## Panel identity and system status

`connect()` reads the panel's version (`? `) and identity (`?ZX1`) once and keeps them as `panel.identity`;
reading it sends nothing, it is read again on every new connection, and it stays readable after `disconnect()`.
A failed `connect()` clears it (reading it then raises `DMPConnectionError`), so it never describes an earlier
panel.

```python
identity = panel.identity
print(identity.mac, identity.serial, identity.model, identity.firmware_level, identity.build_date)
# 000b9402c5a9 00035FE1 X150 213 2021-12-17
```

`mac` is 12 lowercase hex digits (pydmp's canonical form: `?ZX1` sends uppercase, and the case discovery's
`Host` uses is unconfirmed **[bench]**, "Discovery (SDDP)" in the protocol reference), `serial` 8 uppercase
hex digits, and `model` the version reply's token (`X150`, not the `XR150` of discovery), so match panels by `mac`,
compared case-insensitively. A panel newer than
firmware 213 (the newest the protocol reference proves) logs one WARNING per connection and is read with the
newest row layouts, except the programming pages, which refuse levels 600 and up.

`refresh()` also reads the system status (`?WS`) into `snapshot.system`; `get_system_status()` reads it alone:

```python
from pydmp import SystemItemState

status = await panel.get_system_status()
if status.ac_power is SystemItemState.TROUBLE:
    ...
```

| `SystemStatus` field | `?WS` position | Notes |
|---|---|---|
| `telephone_line_1` | 3 | `None` when no dialer path is programmed |
| `ac_power` | 5 | |
| `battery` | 6 | |
| `tamper` | 8 | |
| `printer` | 9 | |
| `wireless` | 11 | `None` when wireless is not enabled |
| `telephone_line_2` | 13 | `None` when no dialer path is programmed |

Each item is `SystemItemState.NORMAL` (the panel's `N` or `R`), `SystemItemState.TROUBLE` (`T`) or `None` (not
used, `-`).

`get_inventory()` returns the counts of programmed areas, zones and users (`Inventory`; `unlabelled` holds the
reply's last two counts, whose meaning the reference does not name). It is slow (the panel scans every user
slot, so it waits up to 60 s) and holds the status cursor it shares with the area and zone scans, so a
concurrent `refresh()` waits for it: read it on demand, not on every poll.

## Doors, keypad messages and the panel clock

```python
await panel.door_access(1)  # !J01: momentary access at door 1
await panel.keypad_message(1, "Back at 5")  # !M: shown upper-case on keypad 1
await panel.keypad_message(1, "")  # clear keypad 1's message

clock = await panel.get_clock()  # ?EMS0000000001
print(clock.local_time, clock.weekday, clock.offset_code)
# 2026-12-04 14:30:05 6 5
```

`door_access()` takes a door 1-96 (never `00`); the panel answers `-JA`, raised as `DMPCommandNAKError`, for a
door it does not have. `keypad_message()` takes a keypad 1-16 and up to 16 printable ASCII characters without
`^` (the panel's clear marker); the panel answers `+M` even for a keypad that is not installed, so success does
not prove the message was shown. The `+J`, `-JA` and `+M` replies are **[bench]** (protocol reference open
item 6).

`get_clock()` returns a `PanelClock`: the panel's naive local wall time (it has no time zone), the weekday it
stores (1-7, Sunday = 1) and its hour-offset code. Setting the clock is hazardous (see [Safety](safety.md)):

```python
from datetime import datetime

panel = DMPPanel(allow_hazardous=True)
await panel.connect(host, "1", "ABCD1234")
await panel.set_clock(datetime(2026, 12, 6, 13, 5, 9))  # panel-local wall time, naive, 2000-2099
print(await panel.get_clock())  # read it back: +D proves nothing
```

`set_clock()` computes the weekday from the date and, without `offset_code=`, reads the panel's offset code
first and sends it back unchanged, so the time is written as given. The panel never stores an `offset_code=`
you pass: a value other than its own shifts the hour written (protocol reference "Set time `!D`"). Every field is
checked before anything is sent, because the panel answers `+D` to every `!D`, even one it ignored (**[bench]**,
open item 6): confirm the change with `get_clock()`.

## Zone types and other programming

The programming pages are the only source of a zone's **type** (night, exit, fire, …). They are read-only:

```python
from pydmp import ZoneType

scan = await panel.get_zone_programming()  # ?Zl001, ?Zl003, … (numbers with a zone slot): every programmed zone
for zone in scan.records:
    print(zone.number, zone.name, zone.zone_type.name, zone.area)
print(panel.zone(1).zone_type)  # the read also sets each zone handle's type
one = await panel.get_zone_programming(zone=5)  # ?ZL005: one zone (no row for a number with no zone slot)
unused = one.skipped == 0 and [zone.zone_type for zone in one.records] == [ZoneType.UNUSED]
```

`get_area_programming()`, `get_output_programming()` and `get_device_programming()` return the same
`ProgrammingScan`: `records` in panel order and `skipped`, the number of malformed rows that were dropped. A
zone missing from `records` is not proof that it was removed, because its row may have been skipped: treat a
zone as stale only when it reads `ZoneType.UNUSED`, and only in a scan with `skipped == 0`; a read that returns
no row at all proves nothing. Each record keeps every field of its row as sent in `fields`; `to_dict()` leaves
the area account number out unless `include_secrets=True`. The rows' layout depends on the panel's firmware
level; `?Za` needs level 100 or later. Field meanings are not yet checked against known programming, and the
area lists (`armed_areas`, `access_areas`, `egress_areas`) read mask bit `a-1` as area `a` (**[bench]**, open
items 5 and 7).

`get_output_groups()`, `get_key_fobs()` and `get_holidays()` return a `ProgrammingScan` too (`OutputGroup`,
`KeyFob` with four `KeyFobButton`s, `Holiday` slots 1-40; empty `A0000` slots are left out), and
`get_output_options()` returns the one `OutputOptions` record, whose `assignments` name the output for each panel
condition (`None` when none is assigned or the firmware level does not send that role). Codes such as a button's
`action` stay as sent; the protocol reference lists them.

## Realtime Status

Use the realtime S3 server to receive events as they happen. See the [Realtime Status (S3)](realtime-status.md) guide for details.

```python
from pydmp import DMPStatusServer

server = DMPStatusServer(host="127.0.0.1", port=5001)
server.subscribe(print)  # each acknowledged event, as a ParsedEvent
await server.start()
```

## Staying connected

`start_keepalive()` sends `!H` every 10 seconds (send to send) and accepts only the panel's `*H`. After 3
consecutive missing or wrong replies, the panel's `+V` (it ended an idle session) or a dropped socket, it
disconnects the panel and then calls `on_disconnect` once with `DMPTimeoutError`, `DMPSessionExpiredError` or
the `DMPConnectionError`. A refused login raises `DMPAuthenticationError`; ask for a new key only when
`exc.requires_reauth` is true, and retry later for `AuthFailure.BUSY` or `NOT_ALLOWED`.

`PanelSupervisor` does the reconnecting for you: after a lost connection it retries after 10, 20, 40, …
up to 300 seconds, logs in again at once after a `+V` that ends a session older than the first delay,
stops on a wrong key or account (`AUTH_FAILED`) and reports every availability change. A connection lost
again while `resync` or an availability callback still runs starts the next retry.

```python
from pydmp import Availability, DMPError, DMPPanel, PanelCredentials, PanelSupervisor

panel = DMPPanel()
credentials = PanelCredentials(host="192.168.1.100", account="00001", remote_key="YOURKEY")


def availability_changed(state: Availability, error: DMPError | None) -> None:
    print(f"panel {state}: {error}")


async with PanelSupervisor(panel, credentials, resync=panel.refresh) as supervisor:
    supervisor.on_availability_change(availability_changed)
    await panel.arm_areas([1])
```

`start()` (or entering the `async with`) connects once and raises if that fails; `stop()` (or leaving it)
cancels any reconnect and disconnects, also when called from an availability callback. `resync` runs after
every reconnect; an exception from it counts as a failed attempt. `Backoff` rejects delays that never back
off (`DMPInvalidParameterError`).

## Disconnect

```python
await panel.disconnect()
```

## Sync API

`DMPPanelSync` has every `DMPPanel` method except the `area()`/`zone()`/`output()` handle getters (use `get_area()`/`get_zone()`/`get_output()`) as a blocking call. It runs the panel on its own event loop in a
daemon thread, so it also works inside a running event loop, and keep-alive keeps running between calls.
Callbacks you pass (`on_disconnect`) run on that thread and must not call the sync object. Leaving the
`with` block disconnects and stops the thread (or call `disconnect()` and then `close()`).

```python
from pydmp import DMPPanelSync

with DMPPanelSync() as panel:
    panel.connect("192.168.1.100", "00001", "YOURKEY")
    panel.start_keepalive()
    panel.arm_areas([1], instant=True)
    panel.refresh()
    print(panel.get_area(1).state)
```

`get_areas()`, `get_zones()` and `get_outputs()` (and the single getters) still return the 1.x
`AreaSync`/`ZoneSync`/`OutputSync` wrappers in 2.x; their properties are not deprecated, their `*_sync`
methods are (see [Deprecated in 2.0, removed in 3.0](migration.md#deprecated-in-20-removed-in-30)).
