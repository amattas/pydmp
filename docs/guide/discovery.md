# Discovery

DMP XR-series panels announce themselves on the local network with SDDP, Control4's Simple Device Discovery
Protocol (not SSDP), on UDP `239.255.255.250:1902`. pydmp can find them two ways, without a panel session or
remote key: an active search, which asks every panel to answer now, and a passive listener, which tracks the
announcements panels send on their own. The datagram format is in the
[wire protocol reference](../protocol.md#discovery-sddp).

## Active search

`discover()` sends one `SEARCH dmp:security SDDP/1.0` with a random `Tran` id and collects the `SDDP/1.0 200 OK`
replies for `timeout` seconds (default 3). It returns one `DiscoveredPanel` per MAC, sorted by MAC, or `[]`
when nothing answers. A MAC that answers from two addresses is left out, with a warning (see
[Security](#security)).

```python
import asyncio

from pydmp import discover


async def main() -> None:
    for panel in await discover(timeout=3.0):
        print(panel.host, panel.mac, panel.model)


asyncio.run(main())
```

Blocking code uses `discover_sync()`, which takes the same arguments and also works inside a running event
loop:

```python
from pydmp import discover_sync

panels = discover_sync(timeout=3.0)
```

On a host with more than one network interface, pass `bind="<local IPv4 address>"` to send from, and listen
on, the interface that faces the panels. `target=("<panel IP>", 1902)` sends the search to one panel instead
of the group (an IPv4 address: a host name raises `DMPDiscoveryError`); whether a panel answers a unicast `SEARCH` is **[bench]** (not yet confirmed on a real panel).

The panel answers from the requester's port number, not from 1902, so pydmp does not filter replies on their
source port. A reply that does not echo the search's `Tran` is dropped.

## Passive listener

`SddpListener` joins the group on port 1902 and tracks `NOTIFY ALIVE` announcements. Iterate it inside
`async with` to get one `DiscoveryChange` per change:

```python
from pydmp import SddpListener
from pydmp.discovery import ChangeKind


async def watch() -> None:
    async with SddpListener() as listener:
        async for change in listener:
            if change.kind is ChangeKind.JOINED:
                print("found", change.panel.mac, "at", change.panel.host)
            elif change.kind is ChangeKind.CHANGED:
                print(change.panel.mac, "now announces", change.panel.host)
            else:  # ChangeKind.EXPIRED
                print(change.panel.mac, "went quiet")
```

- `JOINED`: the first announcement of a MAC.
- `CHANGED`: a known MAC announced a different host, model or type. A re-announcement with the same fields
  only refreshes `last_seen`.
- `EXPIRED`: no announcement for `Max-Age` seconds (90 in the reference sample). A panel never announces that
  it leaves (it sends no offline notice), so expiry is the only way one disappears. Panels re-announce at
  about two thirds of `Max-Age` (about every 60 s, **[bench]**).

`listener.panels` is a read-only mapping of the panels tracked now, keyed by MAC. The listener sets
`SO_REUSEADDR` (and `SO_REUSEPORT` where the platform has it), so it can share port 1902 with a Control4
controller or another listener on the same host. A listener can be entered again after it exits (to restart
it on a network change, for example); each `async with` block starts with no panels and no pending change.
Entering one that is already open raises `RuntimeError`. `SddpListener` has no synchronous counterpart;
blocking code uses `discover_sync()`.

## Results

| `DiscoveredPanel` field | Meaning |
|---|---|
| `host` | The IP address the datagram came from |
| `mac` | The MAC from `Host`, 12 lowercase hex digits |
| `model` | The `Host` prefix, upper-cased, for example `XR150` |
| `sddp_type` | The `Type` value as sent, for example `dmp:security:XR150` |
| `max_age` | Seconds the announcement stays valid (1 to 1800; not part of equality or hashing) |
| `last_seen` | When it was last seen, on the listener's monotonic clock (not part of equality or hashing) |

`DiscoveredPanel` is frozen and hashable; two discoveries are equal when `host`, `mac`, `model` and
`sddp_type` are, the rule by which the listener reports `CHANGED`. `mac` is the same MAC the panel reports
through `?ZX1`, so a discovery matches a configured panel by `DiscoveredPanel.mac == panel.identity.mac`.

`DiscoveredPanel.model` comes from the SDDP `Host` prefix (for example `XR150`), and `PanelIdentity.model` is
the `? ` token (for example `X150`); they are different strings for the same panel. Match panels by `mac` only.

Which feature bits select the model a panel advertises is **[bench]**, so pydmp takes the model from `Host`,
never from `Type`. The case of the MAC in `Host` is **[bench]** too; pydmp accepts either and reports it in
lowercase.

## Security

Discovery results are unauthenticated: any host on the LAN can announce a known panel's MAC. The listener
binds the group address, so it hears only datagrams sent to the group, not unicast from a routed host; on
Windows, which cannot bind a multicast address, it binds port 1902 on every local address, so a routed host
that can reach that port can announce a MAC too.

`bind` chooses the interface that joins the group. On Linux it is also the only interface the listener hears
the group on: pydmp turns `IP_MULTICAST_ALL` off, so a join made by another program on the host does not let
announcements from another segment through (SSDP uses the same group address, and a program such as Home
Assistant may join it on every interface). On macOS and the BSDs a socket bound to the group may still receive
the group's datagrams from every interface the host has joined it on, so there `bind` does not filter which
segment an announcement comes from; keep untrusted segments off the host or apart from the panels' network.
On Windows the listener binds the wildcard, as above.

pydmp takes `host` from the datagram's source and requires the echoed `Tran` on search replies, but that does
not prove the sender is the panel. A search that hears one MAC from two addresses leaves it out of the result
rather than pick either. Connecting sends the remote key in clear text, so a host change for a configured
panel must be confirmed by the user before the key is sent to the new address.

pydmp also drops a datagram whose `From` header names another address than the one it came from or whose
`Type` holds a control character (so `sddp_type` is safe to print, though it is still untrusted text), and never
logs datagram contents (only the sender, the length and why a datagram was dropped).

## Limits

- **Ethernet only.** Panels announce on their wired Ethernet port, not over Wi-Fi or cellular.
- **Same network segment.** SDDP is multicast with a TTL of 32 and is not routed between subnets or VLANs
  unless your network forwards multicast.
- **Containers.** Docker bridge networks do not forward multicast: run with host networking, or enter the
  panel's IP address by hand. In a bridge network `discover()` returns `[]` after its timeout, or raises
  `DMPDiscoveryError` when the socket cannot be set up; it never hangs.
- Untrusted input is bounded: datagrams over 512 bytes are dropped, at most 64 panels are tracked, and a
  `Max-Age` above 1800 s is treated as 1800 s.

## Errors

`discover()`, `discover_sync()` and entering `SddpListener` raise `DMPDiscoveryError` (a `DMPError`) when the
socket cannot be created, bound, joined to the group or sent on; the message names the step and the address.
They raise it too, before any socket is opened, for an argument they refuse: a `timeout` that is not a finite
number (`discover()`, `discover_sync()`), or a `bind`, `group` or `target` address that is not a dotted-quad
IPv4 address (a host name, `127.1` shorthand or trailing text, none of which is ever passed to the resolver).
A malformed or foreign datagram never raises and never ends a search or a listener. A listener whose tracking
fails (for example a custom clock that raises) logs the error and ends its iteration.

`discover_sync()` also raises `DMPTimeoutError` (a `DMPConnectionError`) if the search has not finished 2 s
after `timeout`, for example because the host stalled; catch `DMPError` to handle both.

## Command line

```bash
pydmp discover [--timeout|-t 3] [--bind|-b ADDR] [--target HOST[:PORT]] [--json|-j]
```

See [CLI](cli.md#discovery).
