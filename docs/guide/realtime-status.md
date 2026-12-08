# Realtime Status (Serial 3)

The panel pushes events as they happen (zone alarms, arming changes, door access, realtime zone status) over
its own outbound connection, not as replies on the command port. pydmp's `DMPStatusServer` accepts that
connection, checks and acknowledges each frame, and hands you a typed `ParsedEvent`.

## Panel prerequisites

Program the panel to send PC Log reports with comm type NET to the host and port pydmp listens on, with
realtime status enabled for each zone you want reported and area open/close reports on.

`DMPStatusServer()` binds `127.0.0.1:5001` by default. That is pydmp's choice, not a panel default: a panel
on the LAN cannot reach a loopback address, so pass `host="0.0.0.0"` (or the address of the interface facing
the panel) and the port you programmed.

## Receive events

```python
import asyncio

from pydmp import DMPStatusServer, ParsedEvent


def on_event(evt: ParsedEvent) -> None:
    if evt.is_replay:
        return  # an older event the panel re-sent; see "Late events" below
    print(evt.category, evt.type_code, evt.area_number, evt.zone_number, evt.zone_name)


async def main() -> None:
    server = DMPStatusServer(host="0.0.0.0", port=5001)
    unsubscribe = server.subscribe(on_event)
    await server.start()
    try:
        await asyncio.sleep(3600)
    finally:
        unsubscribe()
        await server.stop()


asyncio.run(main())
```

`subscribe()` takes a sync or async callback and returns a function that removes it. Callbacks run on the
listener's event loop, in subscription order, one event at a time. A callback that raises is logged with its
traceback and the others still run.

## What the listener checks

Each frame is one line:

```
STX <CRC4> SP SP <acct5> SP &<min5> Z<e>\<LLL>\<fields…>\ CR
```

- `CRC4` is 4 hex digits of CRC-16/ARC (polynomial `0xA001` reflected, initial value 0) over the rest of the
  line after the CRC field, CR excluded.
- `acct5` is the panel account, right-justified and space-padded; it is echoed in the reply.
- `&<min5>` (or `/<min5>`) is the number of minutes since the event occurred.
- `LLL` is the length from `Z` through CR. pydmp reads it but does not enforce it **[bench]**.

The listener answers before anything is dispatched:

| Line | Reply | Dispatched |
|---|---|---|
| Valid CRC, a `Z` event | ACK `STX <acct5> 0x06 CR` | yes, after the ACK |
| Valid CRC, not a `Z` event (another dialect) | ACK | no |
| Bad CRC | NAK `STX <acct5> 0x15 CR` (the panel is expected to resend **[bench]**); a WARNING at most once a minute | no |
| Not a frame (no STX, short or malformed header) | none; a WARNING at most once a minute | no |

Events wait in a bounded queue (`queue_size=256`); when it is full the oldest event is dropped and one WARNING
is logged per overflow. At most `max_connections` (8) panel connections are served at once, a line longer than
1024 bytes closes its connection, and a connection that sends no valid frame for `idle_timeout`
seconds (300) is closed; the panel is expected to reconnect for its next event **[bench]**. Each limit must be at least 1 (`idle_timeout`
above 0), or the constructor raises `DMPInvalidParameterError`. Whether the panel keeps an idle connection
open is not yet confirmed on a real panel **[bench]**. The junk WARNINGs (bad CRC, not a frame, over-long
line) and the refused-connection WARNING are logged at most once a minute per kind, across connections, and at
DEBUG otherwise, so a host sending junk (between valid frames, or reconnecting for each line) cannot flood the
log. `stop()` aborts open connections rather than waiting to flush their replies.

Frames are not authenticated: the CRC only detects corruption. Bind the listener to the interface facing the
panel, or restrict it with firewall rules.

## Late events

The panel retries an unacknowledged event for up to 45 days, so an event can arrive long after it happened.
`ParsedEvent.minutes_ago` carries the header's minutes field and `is_replay` is `minutes_ago > 0`. Skip
replays when you update live state; `apply_event()` does unless you pass `include_replays=True`. Past events
read with `get_event_history()` are always replays ([Event history](event-history.md)).

## The event

`parse_s3_message()` turns a message into a `ParsedEvent` (the listener does this for you):

- `category` is the event definition as `DMPEventType` (`Za`, `Zq`, `Zc`, …, `Zn` lockdown); `None` for an
  unknown one.
- `code_enum` is the type code as the category's enum: `DMPZoneEvent` for `Za Zr Zt Zw Zx Zy Zb`,
  `DMPArmingEvent` for `Zq`, `DMPRealTimeStatusEvent` for `Zc`, `DMPAccessEvent` for `Zj`, `DMPUserCodeEvent`
  for `Zu`, `DMPScheduleEvent` for `Zl`, `DMPHolidayEvent` for `Zg`, `DMPEquipmentEvent` for `Ze`,
  `DMPServiceUserEvent` for `Zm`.
- `area`/`area_number`/`area_name`, `zone`/`zone_number`/`zone_name`, `device`/`device_name` and
  `user`/`user_name` come from the `a`, `z`, `v` and `u` sub-messages; `qualifiers` from the `e` ones (`"AC"`:
  all areas armed; the layout after the `e` is not given by the reference **[bench]**).
- For `Zs` (system message) `system_code` is the number from the type field (`"070"`) and `system_text` its
  text when known.

Names lose the 16-character padding some panels add and are otherwise kept as received. The panel sends a `\`
in a name as `/` and a `"` as `'`; that cannot be undone, since a name may hold a real `/` or `'` (`N/E DOOR`).

## Update a panel's zones and areas

`panel.attach_status_server(server)` applies every event of a listener to the panel's zones and areas, and a
user-code change (`Zu`) refreshes a user list your code already loaded (`check_code()`), at most once a
minute. Call it on the panel's event loop:

```python
from pydmp import DMPPanel, DMPStatusServer

panel = DMPPanel()
await panel.connect("192.168.1.100", "1", "YOUR_KEY")
await panel.refresh()
server = DMPStatusServer(host="0.0.0.0", port=5001)
panel.attach_status_server(server)
await server.start()
# ... panel.zone(3).state follows the events ...
panel.detach_status_server(server)
```

Events whose account is not the account of the panel's last successful `connect()` are ignored (all of
them before the first one), so several panels can share one listener. Events are applied while the command
session is down too: Serial 3 is the panel's own connection and keeps reporting. To apply events yourself, subscribe and call `panel.apply_event(event)`; it does no account
filtering, so check `account_matches(event.account, account)` first. It returns whether a state changed. A zone
or area an applied event names is created if the panel holds none with that number yet, as `panel.zone(n)` does.

| Event | State | Source |
|---|---|---|
| `Zx` | zone `X` bypassed | reference: same meaning as the `?WB` letter |
| `Zd` | zone `L` low battery (from `N` only) | reference |
| `Zh` | zone `M` missing (from `O` only) | reference |
| `Zq` `CL` / `OP` | area `A` armed / `D` disarmed (`LA` late to arm: no change) | reference |
| `Zt`, `Zw` | zone `S` | hass-dmp's mapping, not confirmed against `?WB` on a panel **[bench]** |
| `Zr`, `Zy` | zone `N` | hass-dmp's mapping **[bench]** |
| `Zc` `DO` `HO` `FO` / `DC` | zone `O` / `N` | hass-dmp's mapping **[bench]** |

Every mapping obeys the precedence of the `?WB` letter: `X` bypassed wins over every other letter, so a
bypassed zone leaves `X` only on a `Zy` reset; `L` only replaces `N` and `M` only replaces `O`, and a zone not
read yet is not guessed into either. `L` refines `N` ("N normal (L low battery)"), so an event mapped to `N`
leaves `L`; the next `refresh()` clears it. An event the precedence refuses changes nothing and creates no zone
or area.

Every other event (`Za` alarm, `Zb` force-arm, `Zf` walk-test fail, …) changes no state: track alarms in your
application. The event's names update the zone or area name.

## Synchronous code

`DMPStatusServerSync` has the same constructor and runs the listener on its own thread:

```python
from pydmp import DMPPanelSync, DMPStatusServerSync

with DMPPanelSync() as panel, DMPStatusServerSync(host="0.0.0.0", port=5001) as server:
    panel.connect("192.168.1.100", "1", "YOUR_KEY")
    panel.attach_status_server(server)
    server.start()
    ...
```

Its callbacks run on the listener's thread. `DMPPanelSync.attach_status_server` hands each event to the
panel's own thread, so do not call blocking `DMPPanelSync` methods from a listener callback.

## Try it

`pydmp listen --host 0.0.0.0 --port 5001 --json` prints each acknowledged event as one JSON line.
