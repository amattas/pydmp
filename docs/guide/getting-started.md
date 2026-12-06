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
newest row layouts.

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
