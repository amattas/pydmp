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
await panel.connect(host="192.168.1.100", account="00001", remote_key="YOURKEY")
snapshot = await panel.refresh()  # connect() is side-effect free; refresh() reads every area, zone and output

areas = await panel.get_areas()  # List[Area]: every enabled area, state AreaState.ARMED or DISARMED
zones = await panel.get_zones()  # List[Zone]: every zone the panel lists
front = panel.zone(1)  # the one live Zone for number 1, updated in place by every refresh()
outs = list(panel.outputs.values())  # the Outputs refresh() read; get_outputs() would walk ?WQ again
```

## Arm/Disarm

```python
# Arm single area
await areas[0].arm(bypass_faulted=False, force_arm=False, instant=None)
await areas[0].disarm()

# Arm multiple areas in one command
await panel.arm_areas([1, 2], bypass_faulted=True, force_arm=False, instant=True)
await panel.disarm_areas([1, 2])
```

## Zones and Outputs

```python
z = await panel.get_zone(1)
await z.bypass()
await z.restore()

o = panel.output(1)  # or "D01" / "F05"
await o.pulse()
```

## Realtime Status

Use the realtime S3 server to receive events as they happen. See the [Realtime Status (S3)](realtime-status.md) guide for details.

```python
from pydmp import DMPStatusServer, parse_s3_message

server = DMPStatusServer(host="127.0.0.1", port=5001)
server.register_callback(lambda msg: print(parse_s3_message(msg)))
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

`DMPPanelSync` has every `DMPPanel` method as a blocking call. It runs the panel on its own event loop in a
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
