# Migration Guide

This page highlights recent breaking changes that removed temporary compatibility aliases and shims.

## Upgrading to 2.0

### CLI: the hidden `output` command is removed

`pydmp output <OUTPUT> on|off|pulse|toggle`, hidden and deprecated since 1.x, no longer exists. Use
`pydmp set-output <OUTPUT> on|off|pulse|toggle` with the same arguments and `--json/-j`; its JSON result is
unchanged (`{"ok": true, "action": "output", "output": 3, "mode": "pulse"}`). Scripts that still call
`pydmp output` now exit with status 2 and `No such command 'output'`.

### Transport reads one frame per request

**Transport reads one frame per request.** `DMPTransport.send_and_receive()` now returns exactly one reply
frame, ending at its CR (an optional trailing NUL is discarded), instead of every byte received until the line
went quiet. A panel that does not answer within `timeout` raises `DMPTimeoutError` (previously `b""` was
returned), a closed socket raises `DMPConnectionError`, and a reply longer than 4096 bytes raises
`DMPInvalidResponseError` (a `DMPProtocolError`, not a `DMPConnectionError`). A bare `+V` reply to any
request other than `!V0` means the session is not logged in: either the panel ended it (idle expiry, open
item 2 **[bench]** of the protocol reference) or the request was sent before login on a listener that
requires it (open item 1 **[bench]**). It raises `DMPConnectionError`. In every one of these cases the
transport closes itself; reconnect and log in again.
A remote key containing a control character (for example a trailing newline) or a non-ASCII character is
now rejected with `DMPInvalidParameterError` when `DMPPanel.connect()` or `DMPTransportSync(...)` is called,
before any connection is opened; 1.x sent it to the panel as is.
Requests no longer wait an extra second each, so a full status scan is several times faster. `DMPTransport`
itself was removed later in 2.0 (see "Typed replies and errors").

### Typed command registry

- **`DMPCommand` and `pydmp.const.commands` removed.** Commands are frozen `CommandSpec`s in
  `pydmp.wire.registry`; build a request with `SPEC.build(**values)`. Hand-written command strings can no
  longer be sent.
- **`DMPProtocol.encode_command` removed.** Framing is `pydmp.wire.framing.encode_request`; bodies come
  only from `CommandSpec.build`.
- **`DMPTransportSync.send_command` takes a `Request`.** Replace `send_command(DMPCommand.X.value,
  **kwargs)` with `send_command(registry.X.build(**values))`. (`send_command` itself was replaced by
  `request()` later in 2.0, see "Sync facade".)
- **Arming always sends three flags.** `!C<areas>,<B><F><I>`; `instant=None` now sends `N` (no instant
  arm), which is what the panel did before.
- **Areas are validated as 1-32.** `arm_areas`/`disarm_areas` accept integer areas 1-32 (XR550 maximum)
  with no duplicates and raise `DMPInvalidParameterError` (a `ValueError`) otherwise; `Area(panel, n)`
  accepts 1-32.
- **The remote key is sent as exactly 8 bytes.** Trailing spaces are stripped, then the key is
  right-padded with spaces; a key longer than 8 characters or holding a control or non-ASCII character
  (including a trailing tab or CR) raises `DMPInvalidParameterError` (a `ValueError`, not a
  `DMPConnectionError`) before connecting. A blank key of any length becomes 8 spaces. Integrations that
  stored a longer key must validate it at input and treat this error as an authentication failure.
- **Unsafe values are rejected client-side.** `!E` selectors other than `001`, output favorites outside
  `F01`-`F20`, door `D00`, user numbers above 9999, profiles above 100 and output modes other than
  `O S P M T` raise `DMPInvalidParameterError`.

### Typed replies and errors

1. **`pydmp.protocol` is removed** (`DMPProtocol`, `decode_response`, `last_nak_detail` and the `*Response`
   dataclasses). Send commands through `DMPPanel`; a refusal raises a `DMPCommandNAKError` subclass whose
   `code` (`NakCode`) and `text` replace `last_nak_detail`.
2. **`DMPTransport` and `pydmp.transport` are removed.** Use `DMPPanel` (or `DMPTransportSync`, whose
   `request()` returns a typed reply from `pydmp.wire.replies`, e.g. `KeepAlive()` for `!H`).
3. **`DMPAreaError`, `DMPZoneError` and `DMPOutputError` now derive from `DMPCommandNAKError`** and are raised
   only when the panel refuses a command. Connection failures during `Area`/`Zone`/`Output` commands now
   raise `DMPConnectionError` unwrapped. `arm_areas`/`disarm_areas` refusals raise `DMPAreaError`
   (previously `DMPConnectionError`); an arm refused because of faulted zones raises `DMPArmRefusedError`
   with `faulted_zones`. Catching `DMPError` still catches all of them. Command error constructors now take
   `(command, reply)`, e.g. `DMPZoneError("bypass_zone", Nak(NakCode.XU))` with `Nak` from
   `pydmp.wire.replies`; tests can instead script the refusal on `pydmp.testing.FakePanel`.
4. **Replies the library cannot decode raise `DMPInvalidResponseError`**; `--` raises
   `DMPCommandRejectedError`; `+V` raises `DMPSessionExpiredError` (a `DMPConnectionError`). Previously all
   three counted as success. A reply that answers a different command (for example `+X` to an arm) also
   raises `DMPInvalidResponseError`.
5. **`DMPPanel.arm_areas` returns `ArmResult`** (`areas`, and `bypassed`/`forced` for `+CB`/`+CF`) instead
   of `None`. `DMPPanel` also gains `bypass_zone(zone)`, `restore_zone(zone)` and `set_output(output, mode)`.
6. **`pydmp.area`, `pydmp.zone`, `pydmp.output` and `pydmp.const.protocol` are removed**; import `Area`,
   `Zone`, `Output` (and `AreaSync`, `ZoneSync`, `OutputSync`) from `pydmp`. `DEFAULT_PORT` is now
   `pydmp.DEFAULT_PORT`. `DMPResponse` is removed (and `pydmp.const.responses` with it, see "Areas and
   zones"). The exceptions, `ArmResult`, `FaultedZone`, `AuthFailure` and `NakCode` are importable from
   `pydmp`.
7. **CLI:** `set-zone-bypass`/`set-zone-restore` error text now reads
   `bypass_zone refused by panel (-XU): Unused zone.`, and `--json` errors for a panel refusal add a `code`
   field (`{"ok": false, "error": "…", "code": "XU"}`).
8. **CLI exit codes:** each `DMPError` subclass now exits with its own code ≥ 3 (table in the
   [CLI guide](cli.md#exit-codes)); 1 remains the fallback for any other failure; 2 is click's usage error
   and is never used for a library error. Scripts that tested for exit 1 should test for non-zero or the
   specific code.

### Sync facade

1. **`DMPTransportSync.send_command()` is removed.** Build a request from the command registry and call
   `transport.request(request)` (or `expect_ack`/`expect_data`, which raise on a refusal). The ignored
   `encrypt_user_code` and `user_code` parameters are gone: no command carries a user code on a remote-key
   session.
2. **The modules `pydmp.panel_sync` and `pydmp.transport_sync` are removed.** Import `DMPPanelSync` and
   `DMPTransportSync` from `pydmp` (or `pydmp.sync`).
3. **The sync API runs on its own thread.** Each `DMPPanelSync`/`DMPTransportSync` owns a private event
   loop on a daemon thread, so it now works inside a running event loop and keeps keep-alive running
   between calls. Callbacks you pass (`on_disconnect`) run on that thread and must not call the sync
   object (doing so raises `RuntimeError`). Call `close()` or use `with` to stop the thread;
   `DMPPanelSync.__init__` takes the same arguments as `DMPPanel.__init__`. `DMPPanelSync` now has every
   `DMPPanel` method (`arm_areas`, `disarm_areas`, `bypass_zone`, `start_keepalive`, `get_user_codes`, …).
4. **CLI:** `pydmp disarm` accepts a comma-separated area list (`pydmp disarm 1,2`), and its `--json`
   result reports `"areas": [1, 2]` instead of `"area": 1`, like `arm`.

### Login, keep-alive and reconnect

1. **A refused login now fails `connect()`.** `DMPPanel.connect()` and `DMPTransportSync.connect()`
   succeed only on the panel's `+V0`/`+V1` reply. `-VC`, `-VA`, `-VB` and `-VU` raise
   `DMPAuthenticationError` with `reason` set to `AuthFailure.WRONG_KEY`, `NOT_ALLOWED`, `BUSY` or
   `ACCOUNT_MISMATCH`. Start a re-authentication only when `exc.requires_reauth` is true (wrong key);
   treat `BUSY` and `NOT_ALLOWED` as "retry later" and `ACCOUNT_MISMATCH` as a configuration error.
2. **Other login replies are connection errors.** An empty reply, `--` or any unexpected reply raises
   `DMPConnectionError`; no reply raises `DMPTimeoutError`. The socket is closed and `connect()` can be
   called again on the same instance.
3. **Session expiry is reported.** When the panel ends an idle session (unsolicited `+V`), the
   keep-alive disconnects and calls `on_disconnect` with `DMPSessionExpiredError` (a
   `DMPConnectionError`); a command sent on an expired session raises it without reaching the panel.
4. **The keep-alive checks the panel's answer.** `start_keepalive()` now requires `*H`; after 3
   consecutive missing or wrong replies it disconnects and calls `on_disconnect` with
   `DMPTimeoutError`. The interval is measured from send to send.
5. **Internal:** the private `_ACTIVE_CONNECTIONS` set is gone. Accounts `"1"` and `"00001"` now count
   as the same panel for the one-connection-per-panel rule. The low-level
   `pydmp.session.transport.Transport.exchange()` is replaced by `send()` and `read_frame()`; the session
   runs the only reader.
6. **`DMPAuthenticationError` now requires `reason=`.** Construct it as
   `DMPAuthenticationError("...", reason=AuthFailure.WRONG_KEY)` (for example in tests that simulate a
   refused login); `DMPAuthenticationError("rejected")` raises `TypeError`. `requires_reauth` is true
   only for `AuthFailure.WRONG_KEY`.
7. **`connect()` also reads the panel's identity.** After login it reads the version (`? `) and identity
   (`?ZX1`) and exposes them as `panel.identity` (`PanelIdentity`). A panel that refuses either query, returns a
   malformed reply or times out fails `connect()` with `DMPConnectionError` (the typed cause,
   `DMPCommandRejectedError`, `DMPInvalidResponseError` or `DMPTimeoutError`, is its `__cause__`); the connection
   is closed and can be retried, and existing `except DMPConnectionError` handlers keep working.
   `PanelSnapshot` gains `system: SystemStatus | None` (filled by `refresh()`, `None` for `update_status()`), and
   `refresh()` sends one more query (`?WS`).

New in 2.0: `PanelSupervisor`, `PanelCredentials`, `Backoff`, `Availability`, `Clock` and `MonotonicClock`
keep a panel connected for you (see [Staying connected](getting-started.md#staying-connected)). Adopt either
the supervisor or your own reconnect loop, not both.

New in 2.0: `panel.identity`, `get_system_status()`, `get_inventory()` (and their `DMPPanelSync` mirrors),
`PanelIdentity`, `SystemStatus`, `SystemItemState`, `Inventory`, and the CLI group `pydmp system
identity|status|inventory`. See [Panel identity and system status](getting-started.md#panel-identity-and-system-status).

New in 2.0: `DMPUnsupportedFirmwareError` (a `DMPProtocolError`; its `level` is the panel's firmware level)
is raised when a reply's row layout depends on the firmware and the panel's level is older than every
layout pydmp knows.

New in 2.0: panel discovery: `pydmp.discover()`, `discover_sync()`, `SddpListener` and `DiscoveredPanel` find
Ethernet-connected panels on the local network over SDDP; match a result to a configured panel with
`DiscoveredPanel.mac == panel.identity.mac`. A `DiscoveredPanel` is hashable and equal to another when `host`,
`mac`, `model` and `sddp_type` are (`max_age` and `last_seen` are left out). Iterating an `SddpListener` yields
`pydmp.discovery.DiscoveryChange` values (`kind`, `panel`) whose `kind` is a `pydmp.discovery.ChangeKind`
(`JOINED`, `CHANGED`, `EXPIRED`); `listener.address` is the bound address and `pydmp.discovery.SDDP_GROUP` /
`SDDP_PORT` are the multicast group and port. Socket failures raise the new `DMPDiscoveryError` (a `DMPError`
exported from `pydmp` and `pydmp.exceptions`); the CLI adds `pydmp discover` (exit code 19 for that error).
See [Discovery](discovery.md).

### Areas and zones

1. **Area state is armed or disarmed only.** `Area.state` is `AreaState.ARMED` (`"A"`) or
   `AreaState.DISARMED` (`"D"`); the letter `S` and the "Armed (Away)"/"Armed (Stay)" texts are gone, because
   the panel reports no away/stay state. Home, Sleep and Away are just `arm_areas()` area lists (for example
   `01`, `0102`, `010203`); derive them in your application. `pydmp.const.AREA_STATUS` now maps the two states
   to `"Armed"` and `"Disarmed"`.
2. **Removed constants.** `pydmp.const.responses` is removed with `AREA_STATUS_ARMED_AWAY`,
   `AREA_STATUS_ARMED_STAY`, `AREA_STATUS_DISARMED`, `ZONE_STATUS_*` and `DMPResponse`, and so are their
   `pydmp.const` re-exports. Use `pydmp.AreaState` and `pydmp.ZoneState`; both are `StrEnum`s, so comparisons
   with `"A"`, `"D"`, `"N"` … and letter-keyed dicts still work.
3. **No invented states.** `arm()`/`disarm()` no longer set `"arming"`/`"disarming"`; the state changes on the
   next `refresh()` or event. Before the first read `state` is `None` (was `"unknown"`), so handle `None`
   before looking a state up in a dict. `update_state()` and the `Area`/`Zone` constructors accept a member or
   its letter and raise `DMPInvalidParameterError` for any other letter.
4. **New zone state.** `ZoneState.UNUSED` (`"-"`) is reported for a zone in the panel's fourth electrical
   state; `pydmp.const.ZONE_STATUS` names it `"Unused"`.
5. **`update_status()` is deprecated.** Use `snapshot = await panel.refresh()`; it returns a `PanelSnapshot`
   (frozen `AreaInfo` and `ZoneInfo` values) and updates the live entities. `update_status()` still works,
   warns and is removed in 3.0 (see the table below). `PanelSupervisor(..., resync=panel.refresh)` is the
   resync to use.
6. **Entity registry.** The private `_areas`/`_zones`/`_outputs` dicts are gone. Use `panel.zone(n)` /
   `panel.area(n)` / `panel.output(n)` (get-or-create, one instance per number, updated in place by every
   refresh) and the read-only `panel.zones` / `panel.areas` / `panel.outputs` mappings. `get_areas()` and
   `get_zones()` read the panel only when this connection has not refreshed yet, then return the entities the
   last refresh listed.
7. **Areas come from `?WA`.** `get_areas()` lists every enabled area, including areas without zones, and
   areas carry `in_alarm`, `in_schedule` and `late`. Area numbers 1-32 are accepted. `pydmp get-areas` shows
   the alarm and late flags, and its `--json` rows carry all three.
8. **Complete zone scan.** `refresh()` reads every `?WB` page until the panel's end page, so panels with many
   zones report all of them (1.x stopped after 11 pages). A scan that does not end within 200 pages raises
   `DMPInvalidResponseError`.

### Serial 3 events

1. `pydmp.status_server` and `pydmp.status_parser` are removed. Import `DMPStatusServer`, `S3Message`,
   `ParsedEvent` and `parse_s3_message` from `pydmp` (unchanged) or from `pydmp.events.server`,
   `pydmp.events.model` and `pydmp.events.parser`.
2. `DMPStatusServer` now verifies each frame's CRC-16/ARC. A frame with a bad CRC is answered with NAK
   (`STX <account> 0x15 CR`) and is not delivered; a line that is not a Serial 3 frame gets no reply.
   Before 2.0 every line with an account was ACKed and delivered.
3. Callbacks run after the ACK from a bounded queue (256 events by default, `queue_size=`); when it is
   full the oldest event is dropped and one WARNING is logged. A raising callback is logged with its
   traceback and the other callbacks still run. At most `max_connections` (default 8) panel connections are
   accepted at once, and a connection that sends no complete line for `idle_timeout` seconds (default 300)
   is closed; the panel reconnects for its next event. Serial 3 frames are not authenticated (the CRC only
   detects corruption): restrict the listener with firewall rules or bind it to the interface facing the
   panel.
4. `DMPStatusServer.register_callback()` is deprecated and will be removed in 3.0. Use
   `subscribe(callback)`: the callback receives a `ParsedEvent` and the call returns a function that
   unsubscribes. `register_callback()` still passes `S3Message` and now returns that function too.
5. `DMPStatusServer.remove_callback()` is removed. Call the function returned by `subscribe()` or
   `register_callback()`.
6. `ParsedEvent.system_code` is now the `Zs` system-message number from the type field (for example
   `"070"`); it was always `None` for real frames.
7. `DMPEventType.LOCKDOWN` (`Zn`) is new, and `Zb`, `Zj` and `Zm` events now set `code_enum`. Code that
   warns on unhandled categories should handle or ignore `Zn`.
8. Names in `ParsedEvent` are decoded: `/` becomes `\` and `'` becomes `"`; 16-character padding is
   removed. New fields: `area_number`, `zone_number`, `user`, `user_name`, `qualifiers`, `minutes_ago`,
   `is_replay`.
9. Events with `is_replay=True` happened `minutes_ago` minutes earlier and were re-sent by the panel.
   Skip them when updating live state, as `apply_event()` does unless `include_replays=True`.
10. `DMPPanel.attach_status_server()` takes a `DMPStatusServer` or `DMPStatusServerSync`, must be called
    from the panel's event loop, and now also applies each event to the panel's zones and areas. Events
    whose account differs from the panel's account are ignored, and a user-code change (`Zu`) refreshes an
    already-loaded user list at most once a minute.
11. `S3Message` and `ParsedEvent` are now frozen, slotted dataclasses: their fields can no longer be
    assigned, and they have no `__dict__`. Use `dataclasses.replace()` to derive a changed copy.

New in 2.0: `DMPStatusServerSync` (the listener for synchronous code), `DMPPanel.apply_event()` /
`DMPPanelSync.apply_event()` and `account_matches()`. See [Realtime Status](realtime-status.md).

### User codes and profiles

1. `UserCode` and `UserProfile` are frozen and exported from `pydmp`. `pydmp.user` and `pydmp.profile` are
   removed. `UserCode.number` is an `int`; `profiles` lists assigned profile numbers; `temp_date`, `exp_date`,
   `end_date` and `flags` are replaced by `expiration_date`, `start_date`, `active`, `send_code_to_locks` and
   `temporary`. `UserProfile` masks are decoded to `arm_disarm_areas` and `access_areas` (area numbers), and it
   gains `schedules`, `inactive_audit_days` and `private_doors`.
2. `DMPCrypto` is removed, including `encrypt_user_code()`: no command carries a user code on a remote-key
   session. User rows are deobfuscated inside `get_user_codes()`.
3. `get_user_codes()`/`get_user_profiles()` now read every populated record and raise
   `DMPCommandRejectedError` when the panel rejects a page (`--`), `DMPCommandNAKError` on a NAK token and
   `DMPInvalidResponseError` on an unexpected reply, instead of returning a partial list.
4. `check_code()` raises the underlying `DMPError` when it cannot refresh the user cache; it used to return
   `None`.
5. CLI: `get-users`, `get-profiles` and `check-code --json` use the new field names.

### Safety tiers

1. **Hazardous commands need an explicit opt-in.** `DMPPanel`, `DMPPanelSync` and `Session` accept the
   keyword-only `allow_hazardous: bool = False` (read back through the read-only `allow_hazardous` property).
   Methods marked `@hazardous` (the first is `set_clock()` in 2.1) raise `DMPHazardousDisabledError` before
   sending anything unless it is `True`, and `Session.request` refuses a hazardous request on its own as well.
   The new exception `DMPHazardousDisabledError` is a `DMPError` exported from `pydmp`; its `command` attribute
   names the refused command. `Session.request` and `DMPTransportSync.request` accept only command-registry
   specs: a hand-built `CommandSpec`, or a copy of a registry spec, raises `DMPInvalidParameterError`. No 1.x
   method is hazardous, so existing code is unaffected. See [Safety](safety.md); the CLI equivalent is the
   global `--allow-hazardous` flag, and a refusal exits with its own code (18), never 2.
2. **CLI hides secrets by default.** `pydmp get-users` and `pydmp check-code` print user codes and PINs as
   `****` in table and `--json` output. Pass the global flag `--show-secrets` (`pydmp --show-secrets
   get-users`) to print them.
3. **DEBUG wire logging redacts more.** `!P=`/`!U` request bodies are now replaced by the redaction marker, as
   the `!V2` key and the `*P=`, `*U`, `*ZZ`, `*ZI` and `*Zn` payloads already are. During `get_user_codes()`,
   `get_user_profiles()` and `check_code()`, for every secret-bearing command (`!V2`, `?P=`, `?U`) and for a
   frame no request owns, only the command root and frame length are logged (`>>> ?P= [14 bytes,
   sensitive]`). Anything that parsed pydmp's DEBUG output must stop relying on these payloads.

### Deprecated in 2.0, removed in 3.0

These names still work in every 2.x release, unchanged for existing code, and emit a `DeprecationWarning` at
your call that names the replacement. They are removed in 3.0. Run your code with
`python -W error::DeprecationWarning` (or read pytest's warning summary) to find every use. Reading
properties (`area.state`, `zone.is_bypassed`, `output.is_on`, …) is not deprecated: from 3.0 the same
getters return `Area`, `Zone` and `Output`, which have the same properties.

| 1.x (deprecated in 2.0) | Replacement | Removed in |
|---|---|---|
| `AreaSync` (constructing it) | `Area` with `DMPPanelSync.arm_areas()`/`disarm_areas()` | 3.0 |
| `AreaSync.arm_sync()` | `DMPPanelSync.arm_areas([n])` (`bypass_faulted=`, `force_arm=`, `instant=` as keywords) | 3.0 |
| `AreaSync.disarm_sync()` | `DMPPanelSync.disarm_areas([n])` | 3.0 |
| `AreaSync.get_state_sync()` | `DMPPanelSync.refresh()`, then read `.state` | 3.0 |
| `ZoneSync` (constructing it) | `Zone` with `DMPPanelSync.bypass_zone()`/`restore_zone()` | 3.0 |
| `ZoneSync.bypass_sync()` | `DMPPanelSync.bypass_zone(n)` | 3.0 |
| `ZoneSync.restore_sync()` | `DMPPanelSync.restore_zone(n)` | 3.0 |
| `ZoneSync.get_state_sync()` | `DMPPanelSync.refresh()`, then read `.state` | 3.0 |
| `OutputSync` (constructing it) | `Output` with `DMPPanelSync.set_output()` | 3.0 |
| `OutputSync.turn_on_sync()` | `DMPPanelSync.set_output(selector, OutputState.STEADY)` | 3.0 |
| `OutputSync.turn_off_sync()` | `DMPPanelSync.set_output(selector, OutputState.OFF)` | 3.0 |
| `OutputSync.pulse_sync()` | `DMPPanelSync.set_output(selector, OutputState.PULSE)` | 3.0 |
| `OutputSync.toggle_sync()` | `DMPPanelSync.set_output(selector, …)` with the mode chosen from `output.state` | 3.0 |
| `OutputSync.set_mode_sync()` (added in 2.0 to close a 1.x gap, deprecated on arrival) | `DMPPanelSync.set_output(selector, mode)` | 3.0 |
| `DMPPanel.update_status()` (still a coroutine, returns `None`) | `DMPPanel.refresh()` | 3.0 |
| `DMPPanelSync.update_status()` | `DMPPanelSync.refresh()` | 3.0 |
| `DMPStatusServer.register_callback()` (still passes `S3Message`; now returns the unsubscribe function) | `DMPStatusServer.subscribe()` | 3.0 |

`AreaSync.arm_sync()` also gains a keyword-only `instant=` in 2.0. A 1.x script keeps running, with one
warning per deprecated call:

```python title="1.x"
areas = panel.get_areas()
areas[0].arm_sync()
state = areas[0].get_state_sync()
```

The same steps without deprecated calls:

```python
panel.arm_areas([1])
panel.refresh()
state = panel.get_area(1).state
```

## Removed Aliases

- `DMPConnection` - use `DMPPanel` (or `DMPTransportSync` for one raw session)
- `DMPConnectionSync` - use `DMPTransportSync`
- `DMPCommandNAK` - use `DMPCommandNAKError`

These were transitional names kept during refactors and are now removed to keep the public API consistent.

## Panel Command Shim Removed

`DMPPanel` no longer falls back to a connection object that implements a `send_command(...)` coroutine, and
it has no private send hook to patch. To exercise the panel in tests, run it against
`pydmp.testing.FakePanel`, a protocol-accurate fake panel on a loopback socket, and script the replies
you need:

```python
from pydmp import DMPPanel
from pydmp.testing import FakePanel

with FakePanel() as fake:
    fake.script("!X005", "-XU")  # the next !X005 is refused: Unused zone
    panel = DMPPanel(port=fake.port)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
```
