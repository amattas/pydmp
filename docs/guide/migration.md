# Upgrading to 2.0

pydmp 2.0 is the only breaking release of the 2.x line. Every change below ships in 2.0.0; later 2.x releases
are additive. Sections are ordered by how likely they are to affect an integration such as hass-dmp. Each section
shows the 1.x code, the 2.0 code, and the exception or value that changed.

## Checklist and deprecations

### Upgrading hass-dmp

- Start reauth only when `exc.requires_reauth` is true; treat `AuthFailure.BUSY` and `AuthFailure.NOT_ALLOWED` as
  not-ready and `AuthFailure.ACCOUNT_MISMATCH` as a repair issue.
- Validate the remote key to at most 8 characters after trailing spaces are stripped (`vol.Length`) in the user,
  reauth and reconfigure schemas, and map `DMPInvalidParameterError` from `connect()` to `invalid_auth` /
  `ConfigEntryAuthFailed`.
- Remove `S` from area-state maps; areas are `A` (armed) or `D` (disarmed).
- Map zone state `-` (`ZoneState.UNUSED`).
- Replace `panel._zones` with `panel.zone(n)` and `panel.zones`.
- Replace `update_status()` + `get_zones()` + `get_areas()` with `snapshot = await panel.refresh()` (or keep
  the getters after `refresh()`); `update_status()` warns in every 2.x release and is removed in 3.0.
- Build area lists from `get_areas()` (`?WA`) instead of `[1, 2, 3]`.
- `arm_areas()` now returns `ArmResult` (1.x: `None`): wrap it where a callback is typed `Awaitable[None]`
  (`async def _arm() -> None: await panel.arm_areas(...)`) in `alarm_control_panel.py`, or widen
  `_async_command` (defined in `entity.py`) to `Awaitable[object]`.
- Fix the `S` area-state fixture in `tests/test_init_dmp_listener.py:470`.
- In tests, build `DMPAuthenticationError("...", reason=AuthFailure.WRONG_KEY)`: `reason` is now required, so
  `DMPAuthenticationError("rejected")` raises `TypeError` (the module-level parametrize lists, from
  `tests/test_config_flow.py:117` and `CONNECTION_ERRORS` at `:183`, make all of that module fail at collection;
  also `tests/test_connection_loss.py` and `tests/test_init_async_setup_and_unload.py`).
- Rewrite `test_bypass_zone_not_cached` in `tests/test_init_dmp_panel.py`: `Zone.bypass()` awaits
  `panel.bypass_zone()` and wraps nothing, so a bare `Mock` panel gives `TypeError`. `DMPZoneError` comes only
  from a panel refusal, e.g. `fake.script("!X001", "-XU")` on `pydmp.testing.FakePanel`.
- `Area.state`/`Zone.state` are `None` until the first `refresh()` (1.x: `"unknown"`); handle `None` wherever a
  state is looked up or formatted: attributes, and the `sensor.py` native value, where
  `ZONE_STATE_TO_STATUS.get(None, "ready")` would report an unread zone as ready.
- `connect()` also reads `? ` and `?ZX1`; a refused, malformed or timed-out reply fails it with
  `DMPConnectionError` whose `__cause__` is the typed error (`DMPCommandRejectedError`, `DMPInvalidResponseError`
  or `DMPTimeoutError`), so the existing `except DMPConnectionError` in setup and the config flow keeps working.
- Ignore events with `is_replay`; add `Zn` and the newly typed categories to the ignore list.
- Drop the `Zf`→`S` zone mapping (`Zf` is walk-test fail, not a zone trouble).
- Replace the deprecated `register_callback()` (removed in 3.0) with `subscribe()`; optionally replace the
  event-to-state code with `panel.apply_event()` and the reconnect loop with `PanelSupervisor`.
- With `PanelSupervisor`, `Availability.AUTH_FAILED` covers both `WRONG_KEY` and `ACCOUNT_MISMATCH`: start reauth
  only when `supervisor.last_error` is a `DMPAuthenticationError` with `requires_reauth` true, otherwise raise a
  repair issue.
- If you adopt discovery: treat `DiscoveredPanel` results as unauthenticated, match panels by `mac` only
  (`PanelIdentity.model` `X150` is not SDDP's `XR150`), and confirm a host change for a configured panel before
  the remote key is sent.
- Pin `pydmp==2.0.0`.

### Deprecated in 2.0, removed in 3.0

Everything in this table still works in every 2.x release and emits a `DeprecationWarning` at your call that
names the replacement. It is removed in 3.0. Run `python -W error::DeprecationWarning` or read pytest's warning
summary to find each use. Reading properties (`area.state`, `zone.is_bypassed`, `output.is_on`, …) is not
deprecated: from 3.0 the same getters return `Area`, `Zone` and `Output`, which have the same properties.

| 1.x (deprecated in 2.0) | Replacement | Removed in |
|---|---|---|
| `AreaSync` (constructing it) | `Area` with `DMPPanelSync.arm_areas()`/`disarm_areas()` | 3.0 |
| `AreaSync.arm_sync()` | `DMPPanelSync.arm_areas([n])` (`bypass_faulted=`, `force_arm=`, `instant=` as keywords) | 3.0 |
| `AreaSync.disarm_sync()` | `DMPPanelSync.disarm_areas([n])` | 3.0 |
| `AreaSync.get_state_sync()` | `DMPPanelSync.refresh()` (also reads outputs, and a `?WQ` failure fails it; no sync `?WA` + `?WB` re-read exists yet, so keep this call for that scope until a scoped refresh lands), then read `.state` | 3.0 |
| `ZoneSync` (constructing it) | `Zone` with `DMPPanelSync.bypass_zone()`/`restore_zone()` | 3.0 |
| `ZoneSync.bypass_sync()` | `DMPPanelSync.bypass_zone(n)` | 3.0 |
| `ZoneSync.restore_sync()` | `DMPPanelSync.restore_zone(n)` | 3.0 |
| `ZoneSync.get_state_sync()` | `DMPPanelSync.refresh()` (also reads outputs, and a `?WQ` failure fails it; no sync `?WA` + `?WB` re-read exists yet, so keep this call for that scope until a scoped refresh lands), then read `.state` | 3.0 |
| `OutputSync` (constructing it) | `Output` with `DMPPanelSync.set_output()` | 3.0 |
| `OutputSync.turn_on_sync()` | `DMPPanelSync.set_output(selector, OutputState.STEADY)` | 3.0 |
| `OutputSync.turn_off_sync()` | `DMPPanelSync.set_output(selector, OutputState.OFF)` | 3.0 |
| `OutputSync.pulse_sync()` | `DMPPanelSync.set_output(selector, OutputState.PULSE)` | 3.0 |
| `OutputSync.toggle_sync()` | `DMPPanelSync.set_output(selector, …)` with the mode chosen from `output.state` | 3.0 |
| `OutputSync.set_mode_sync()` (added in 2.0 to close a 1.x gap, deprecated on arrival) | `DMPPanelSync.set_output(selector, mode)` | 3.0 |
| `DMPPanel.update_status()` (still a coroutine, returns `None`) | `DMPPanel.refresh()` (also reads outputs, and a `?WQ` failure fails it); the 1.x scope is `Area.get_state()` | 3.0 |
| `DMPPanelSync.update_status()` | `DMPPanelSync.refresh()` (also reads outputs, and a `?WQ` failure fails it; no sync `?WA` + `?WB` re-read exists yet, so keep this call for that scope until a scoped refresh lands) | 3.0 |
| `DMPStatusServer.register_callback()` (still passes `S3Message`; now returns the unsubscribe function) | `DMPStatusServer.subscribe()` | 3.0 |

The `OutputSync` actions still update the output's local state as in 1.x, and so does their replacement:
once the panel accepts `DMPPanelSync.set_output()`, the output's live handle takes the read-back state
(`MOMENTARY` reads back `OFF`). Call `get_outputs()` or `refresh()` to read what the panel reports.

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

## New in 2.0

These additions change nothing for existing code. The hazardous ones refuse to run without
`allow_hazardous=True` (CLI: the global `--allow-hazardous` flag); see [Safety](safety.md).

### Panel actions and the clock

`DMPPanel.door_access()` (`!J<NN>`), `keypad_message()` (`!M`) and `get_clock()` (`?EM`, returning the new
top-level `PanelClock`), with the CLI verbs `door-access`, `keypad-message` and `get-clock`. The panel answers
`+M` for a keypad that is not installed too, so success does not prove the message was shown; door access and
keypad message replies are **[bench]** (open item 6 of the [protocol reference](../protocol.md)). The hazardous
`set_clock()` (`!D`, CLI `set-clock`) validates every field client-side; the panel answers `+D` to every `!D`
(**[bench]**, open item 6), so read the clock back with `get_clock()`. See the [CLI guide](cli.md#doors-keypads-clock).

### Programming reads

Read-only access to the programming pages: `get_zone_programming()`, `get_area_programming()`,
`get_output_programming()` and `get_device_programming()` (`?ZL`/`?Zl`, `?Za`, `?Zi`, `?ZF`), and
`get_output_groups()`, `get_key_fobs()`, `get_holidays()` and `get_output_options()` (`?ZG`, `?ZK`, `?ZH`,
`?ZQ`), with the `pydmp program …` verbs. `get_zone_programming()` also sets `Zone.zone_type`. New top-level
exports: `ProgrammingScan`, `ZoneProgramming`, `AreaProgramming`, `OutputProgramming`, `DeviceProgramming`,
`ZoneType`, `BadZones`, `DualAuthority`, `OutputGroup`, `KeyFob`, `KeyFobButton`, `FobButton`, `Holiday`,
`OutputOptions` and `OutputAssignments`. Nothing is written to the panel. Field meanings are not yet checked
against known programming and the `?Zi` walk is inferred from firmware (**[bench]**, open item 7); area masks
read bit `a-1` as area `a` (**[bench]**, open items 5 and 7).

### Event history

`DMPPanel.get_event_history(HistoryWindow(...))` (and `DMPPanelSync`, `pydmp event-history`) reads a window of
the panel's event buffer into an `EventHistory`; `HistoryWindow`, `HistoryBuffer` and `EventHistory` are new
top-level exports. The row split and paging are **[bench]** (open item 6). `get_clock()` sends the same
`?EMS0000000001`. See the [Event history](event-history.md) guide.

### User and profile writes (hazardous)

`write_user()`, `delete_user()` and `write_profile()` (`!P=`, `!U`) and `forgive_user()` (`!E009`, sent as
`!E0091<uuuu>`), all hazardous, with the CLI verbs `write-user`, `delete-user`, `write-profile` and
`forgive-user`. The write round trip and the listing of deleted users are **[bench]** (open item 9); the effect
of forgive user is **[bench]** (open item 10). See [Safety](safety.md#user-and-profile-writes).

### MQTT bridge

`pip install pydmp[mqtt]`, run `pydmp-mqtt` (or `pydmp mqtt`); optional Home Assistant MQTT discovery
(`mqtt.ha_discovery`). See the [MQTT bridge](mqtt.md) guide.

## Breaking changes

### 1. Authentication and sessions

```python title="1.x"
try:
    await panel.connect(host, account, key)  # a wrong key could still "succeed"
except DMPConnectionError:
    start_reauth()
```

```python
try:
    await panel.connect(host, account, key)
except DMPAuthenticationError as exc:  # still a DMPConnectionError
    if exc.requires_reauth:  # AuthFailure.WRONG_KEY
        ...  # ask for a new key
    else:
        ...  # BUSY / NOT_ALLOWED: retry later; ACCOUNT_MISMATCH: configuration error
```

1. **A refused login now fails `connect()`.** `DMPPanel.connect()` and `DMPTransportSync.connect()`
   succeed only on the panel's `+V0`/`+V1` reply. `-VC`, `-VA`, `-VB` (`-VB` on a double login is
   **[bench]**, open item 2 of the [protocol reference](../protocol.md)) and `-VU` raise
   `DMPAuthenticationError` with `reason` set to `AuthFailure.WRONG_KEY`, `NOT_ALLOWED`, `BUSY` or
   `ACCOUNT_MISMATCH`. Start a re-authentication only when `exc.requires_reauth` is true (wrong key);
   treat `BUSY` and `NOT_ALLOWED` as "retry later" and `ACCOUNT_MISMATCH` as a configuration error.
2. **Other login replies are connection errors.** An empty reply, `--`, `+V` or any unexpected reply raises
   `DMPConnectionError`; no reply raises `DMPTimeoutError`. The socket is closed and `connect()` can be
   called again on the same instance (1.x counted such a reply as a successful login).
   `DMPTransportSync.connect()` follows the same rules and, as in 1.x, does nothing when already connected.
3. **The remote key is sent as exactly 8 bytes.** Trailing spaces are stripped, then the key is
   right-padded with spaces; a key longer than 8 characters or holding a control or non-ASCII character
   (including a trailing tab, CR or newline) raises `DMPInvalidParameterError` (a `ValueError`, not a
   `DMPConnectionError`) when `DMPPanel.connect()` or `DMPTransportSync(...)` is called, before any connection
   is opened; 1.x sent it to the panel as is. A blank key of any length becomes 8 spaces. Integrations that
   stored a longer key must validate it at input and treat this error as an authentication failure.
4. **Session expiry is reported.** When the panel ends an idle session (unsolicited `+V`, open item 2
   **[bench]** of the [protocol reference](../protocol.md)), the
   keep-alive disconnects and calls `on_disconnect` with `DMPSessionExpiredError` (a
   `DMPConnectionError`); a command sent on an expired session raises it without reaching the panel.
   `is_connected` is False from the `+V` on, and `connect()` logs in again on a new socket.
5. **The keep-alive checks the panel's answer.** `start_keepalive()` now requires `*H`; after 3
   consecutive missing or wrong replies it disconnects and calls `on_disconnect` with
   `DMPTimeoutError`. The interval is measured from send to send. `stop_keepalive()` now lets a `!H`
   already sent finish (up to `timeout`); to tear down at once, call `disconnect()` alone, which stops
   the keep-alive without that wait.
6. **`DMPAuthenticationError` now requires `reason=`.** Construct it as
   `DMPAuthenticationError("...", reason=AuthFailure.WRONG_KEY)` (for example in tests that simulate a
   refused login); `DMPAuthenticationError("rejected")` raises `TypeError`. `requires_reauth` is true
   only for `AuthFailure.WRONG_KEY`.
7. **Panel identity: `connect()` also reads the panel's identity.** After login it reads the version (`? `)
   and identity (`?ZX1`) and exposes them as `panel.identity` (`PanelIdentity`). A panel that refuses either
   query, returns a malformed reply or times out fails `connect()` with `DMPConnectionError` (the typed cause,
   `DMPCommandRejectedError`, `DMPInvalidResponseError` or `DMPTimeoutError`, is its `__cause__`); the
   connection is closed and can be retried, and existing `except DMPConnectionError` handlers keep working.
   `PanelSnapshot` gains `system: SystemStatus | None` (filled by `refresh()`, `None` for `update_status()`),
   and `refresh()` sends one more query (`?WS`).
8. **Internal:** the private `_ACTIVE_CONNECTIONS` set is gone. Accounts `"1"` and `"00001"` now count
   as the same panel for the one-connection-per-panel rule. The low-level
   `pydmp.session.transport.Transport.exchange()` is replaced by `send()` and `read_frame()`; the session
   runs the only reader.

New in 2.0: `PanelSupervisor`, `PanelCredentials`, `Backoff`, `Availability`, `Clock` and `MonotonicClock`
keep a panel connected for you (see [Staying connected](getting-started.md#staying-connected)). Adopt either
the supervisor or your own reconnect loop, not both.

New in 2.0: `panel.identity`, `get_system_status()`, `get_inventory()` (and their `DMPPanelSync` mirrors),
`PanelIdentity`, `SystemStatus`, `SystemItemState`, `Inventory`, and the CLI group `pydmp system
identity|status|inventory`. See [Panel identity and system status](getting-started.md#panel-identity-and-system-status).
`DMPUnsupportedFirmwareError` (a `DMPProtocolError`; its `level` is the panel's firmware level) is raised when a
reply's row layout depends on the firmware and the panel's level is older than every layout pydmp knows.

New in 2.0: panel discovery: `pydmp.discover()`, `discover_sync()`, `SddpListener` and `DiscoveredPanel` find
Ethernet-connected panels on the local network over SDDP; match a result to a configured panel with
`DiscoveredPanel.mac == panel.identity.mac`. A `DiscoveredPanel` is hashable and equal to another when `host`,
`mac`, `model` and `sddp_type` are (`max_age` and `last_seen` are left out). Iterating an `SddpListener` yields
`pydmp.discovery.DiscoveryChange` values (`kind`, `panel`) whose `kind` is a `pydmp.discovery.ChangeKind`
(`JOINED`, `CHANGED`, `EXPIRED`); `listener.address` is the bound address and `pydmp.discovery.SDDP_GROUP` /
`SDDP_PORT` are the multicast group and port. Socket failures raise the new `DMPDiscoveryError` (a `DMPError`
exported from `pydmp` and `pydmp.exceptions`); the CLI adds `pydmp discover` (exit code 19 for that error).
See [Discovery](discovery.md).

### 2. Area and zone state, scans and the entity registry

```python title="1.x"
await panel.update_status()
area = await panel.get_area(1)
if area.state in ("A", "S"):  # "Armed (Away)" / "Armed (Stay)"
    ...
```

```python
snapshot = await panel.refresh()  # PanelSnapshot
if panel.area(1).state is AreaState.ARMED:  # None until the first refresh()
    ...
```

1. **Area state is armed or disarmed only.** `Area.state` is `AreaState.ARMED` (`"A"`) or
   `AreaState.DISARMED` (`"D"`); the letter `S` and the "Armed (Away)"/"Armed (Stay)" texts are gone, because
   the panel reports no away/stay state. On a panel whose System Arming Type is HSA, Home, Sleep and Away
   are just `arm_areas()` area lists (Home `01`, Sleep `0102`, Away `010203`); derive them in your
   application. The All/Perimeter mapping is **[bench]** (protocol open item 8). `pydmp.const.AREA_STATUS` now maps the two states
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
5. **`update_status()` is deprecated, but `refresh()` is not a drop-in for it.** `snapshot = await
   panel.refresh()` returns a `PanelSnapshot` (frozen `AreaInfo`, `ZoneInfo` and `OutputInfo` values) and
   updates the live entities, but it is a wider read: it also walks the outputs (`?WQ`), and a `?WQ` failure
   fails the whole call (no handle is updated). `update_status()` keeps the 1.x `?WA` + `?WB` scope, still
   works, warns and is removed in 3.0 (see the table above).
   - Async callers: `await panel.area(n).get_state()` (or `zone(n)`) is the non-deprecated read with the
     1.x scope, and it updates every area and zone handle.
   - Sync callers (`DMPPanelSync`, `AreaSync.get_state_sync()`, `ZoneSync.get_state_sync()`): there is no
     non-deprecated area/zone-only re-read yet. `refresh()` is the only non-deprecated re-read and it
     needs `?WQ` to succeed; `get_areas()`/`get_zones()` read the panel only before the first refresh. Keep
     calling `update_status()` (and accept its warning) where a `?WQ` failure must not stop the area and zone
     read, until a scoped refresh lands.

   `PanelSupervisor(..., resync=panel.refresh)`
   resyncs outputs too, so a `?WQ` failure is a failed reconnect attempt (disconnect, `UNAVAILABLE`,
   back-off); the `?WQ` re-send paging is still **[bench]** (docs/protocol.md open item 4).
6. **Entity registry.** The private `_areas`/`_zones`/`_outputs` dicts are gone. Use `panel.zone(n)` /
   `panel.area(n)` / `panel.output(n)` (get-or-create, one instance per number, updated in place by every
   refresh) and the read-only `panel.zones` / `panel.areas` / `panel.outputs` mappings. Each read of a
   mapping returns a point-in-time view: a view you keep does not gain numbers added later by `zone(n)` or
   `refresh()`, so read the property again instead of caching it. `get_areas()` and
   `get_zones()` read the panel only when this connection has not refreshed yet, then return the entities the
   last refresh listed.
7. **Areas come from `?WA`.** `get_areas()` lists every enabled area, including areas without zones, and
   areas carry `in_alarm`, `in_schedule` and `late`, read from the XR150 v213 row layout (other firmware
   levels return narrower rows; unverified). Area numbers 1-32 are accepted. `pydmp get-areas` shows
   the alarm and late flags, and its `--json` rows carry all three.
8. **Complete zone scan.** `refresh()` reads every `?WB` page until the panel's end page, so panels with many
   zones report all of them (1.x stopped after 11 pages). A scan that does not end within 1033 pages raises
   `DMPInvalidResponseError`.

### 3. Serial 3 events

```python title="1.x"
server.register_callback(on_message)  # S3Message
```

```python
unsubscribe = server.subscribe(on_event)  # ParsedEvent; call unsubscribe() to stop
panel.attach_status_server(server)  # or panel.apply_event(event) in your own callback
```

1. `pydmp.status_server` and `pydmp.status_parser` are removed. Import `DMPStatusServer`, `S3Message`,
   `ParsedEvent` and `parse_s3_message` from `pydmp` (unchanged) or from `pydmp.events.server`,
   `pydmp.events.model` and `pydmp.events.parser`.
2. `DMPStatusServer` now verifies each frame's CRC-16/ARC. A frame with a bad CRC is answered with NAK
   (`STX <account> 0x15 CR`) and is not delivered; a line that is not a Serial 3 frame gets no reply. Each
   is logged as a WARNING at most once a minute (DEBUG otherwise), so frames that never verify are visible.
   Before 2.0 every line with an account was ACKed and delivered.
3. Callbacks run after the ACK from a bounded queue (256 events by default, `queue_size=`); when it is
   full the oldest event is dropped and one WARNING is logged. A raising callback is logged with its
   traceback and the other callbacks still run. At most `max_connections` (default 8) panel connections are
   accepted at once, and a connection that sends no valid frame for `idle_timeout` seconds (default 300)
   is closed; the panel is expected to reconnect for its next event **[bench]**. A limit below 1 (or
   `idle_timeout` not above 0) raises `DMPInvalidParameterError`. Serial 3 frames are not authenticated (the CRC only
   detects corruption): restrict the listener with firewall rules or bind it to the interface facing the
   panel.
4. `DMPStatusServer.register_callback()` is deprecated and will be removed in 3.0. Use
   `subscribe(callback)`: the callback receives a `ParsedEvent` and the call returns a function that
   unsubscribes (`pydmp.Unsubscribe`). `register_callback()` still passes `S3Message` and now returns that
   function too.
5. `DMPStatusServer.remove_callback()` is removed. Call the function returned by `subscribe()` or
   `register_callback()`.
6. `ParsedEvent.system_code` is now the `Zs` system-message number from the type field (for example
   `"070"`); it was always `None` for real frames.
7. `DMPEventType.LOCKDOWN` (`Zn`) is new, and `Zb`, `Zj` and `Zm` events now set `code_enum`. Code that
   warns on unhandled categories should handle or ignore `Zn`.
8. Names in `ParsedEvent` have their 16-character padding removed and are otherwise kept as received. A `\`
   or `"` in a programmed name arrives as `/` or `'` and cannot be told apart from a real `/` or `'`. New
   fields: `area_number`, `zone_number`, `user`, `user_name`, `qualifiers`, `minutes_ago`, `is_replay`.
9. Events with `is_replay=True` happened `minutes_ago` minutes earlier and were re-sent by the panel.
   Skip them when updating live state, as `apply_event()` does unless `include_replays=True`.
10. `DMPPanel.attach_status_server()` takes a `DMPStatusServer` or `DMPStatusServerSync`, must be called
    from the panel's event loop, and now also applies each event to the panel's zones and areas. Events
    whose account differs from the account of the panel's last successful `connect()` are ignored (all of
    them before the first one), events are applied while the command session is down, and a user-code change
    (`Zu`) refreshes an already-loaded user list at most once a minute.
11. `S3Message` and `ParsedEvent` are now frozen, slotted dataclasses: their fields can no longer be
    assigned, and they have no `__dict__`. Use `dataclasses.replace()` to derive a changed copy.

New in 2.0: `DMPStatusServerSync` (the listener for synchronous code), `DMPPanel.apply_event()` /
`DMPPanelSync.apply_event()` and `account_matches()`. See [Realtime Status](realtime-status.md).

### 4. Replies and exceptions

```python title="1.x"
await panel.bypass_zone(5)
detail = panel._protocol.last_nak_detail
```

```python
try:
    await panel.bypass_zone(5)
except DMPZoneError as exc:  # a DMPCommandNAKError
    print(exc.code, exc.text)  # NakCode.XU, "Unused zone."
```

1. **`pydmp.protocol` is removed** (`DMPProtocol`, `decode_response`, `last_nak_detail` and the `*Response`
   dataclasses). Send commands through `DMPPanel`; a refusal raises a `DMPCommandNAKError` subclass whose
   `code` (`NakCode`) and `text` replace `last_nak_detail`.
2. **`DMPTransport` and `pydmp.transport` are removed.** Use `DMPPanel` (or `DMPTransportSync`, whose
   `request()` returns a typed reply from `pydmp.wire.replies`, e.g. `KeepAlive()` for `!H`). Before its
   removal the transport already read exactly one reply frame per request, ending at its CR (an optional
   trailing NUL is discarded), instead of every byte received until the line went quiet; requests no longer
   wait an extra second each, so a full status scan is several times faster.
3. **`DMPAreaError`, `DMPZoneError` and `DMPOutputError` now derive from `DMPCommandNAKError`** and are raised
   only when the panel refuses a command. Connection failures during `Area`/`Zone`/`Output` commands now
   raise `DMPConnectionError` unwrapped. `arm_areas`/`disarm_areas` refusals raise `DMPAreaError`
   (previously `DMPConnectionError`); an arm refused because of faulted zones raises `DMPArmRefusedError`
   with `faulted_zones`. Catching `DMPError` still catches all of them. Command error constructors now take
   `(command, reply)`, e.g. `DMPZoneError("bypass_zone", Nak(NakCode.XU))` with `Nak` from
   `pydmp.wire.replies`; tests can instead script the refusal on `pydmp.testing.FakePanel`.
4. **Replies the library cannot decode raise `DMPInvalidResponseError`**; `--` raises
   `DMPCommandRejectedError`; `+V` raises `DMPSessionExpiredError` (a `DMPConnectionError`); a bare `+V`
   means the session is not logged in: the panel ended it (open item 2 **[bench]**) or the request was
   sent before login on a listener that requires it (open item 1 **[bench]**). Previously all
   three counted as success. A reply that answers a different command (for example `+X` to an arm) also
   raises `DMPInvalidResponseError`; after an undecodable or foreign reply the connection is closed (the real
   reply may still be queued). The keep-alive's `on_disconnect` also fires when a desync, timeout or
   cancellation closed the session, at the next keep-alive. `update_status()` now stops at the `*WB-` end
   page instead of always sending ten bare `?WB` continuations. A panel that does not answer within `timeout` raises `DMPTimeoutError`
   (1.x returned an empty reply), a closed socket raises `DMPConnectionError`, and a reply longer than 4096
   bytes raises `DMPInvalidResponseError`; in each case the connection is closed, so reconnect and log in
   again.
5. **`DMPPanel.arm_areas` returns `ArmResult`** (`areas`, and `bypassed`/`forced` for `+CB`/`+CF`) instead
   of `None`. `DMPPanel` also gains `bypass_zone(zone)`, `restore_zone(zone)` and `set_output(selector, mode)`.
6. **`pydmp.area`, `pydmp.zone`, `pydmp.output` and `pydmp.const.protocol` are removed**; import `Area`,
   `Zone`, `Output` (and `AreaSync`, `ZoneSync`, `OutputSync`) from `pydmp`. `DEFAULT_PORT` is now
   `pydmp.DEFAULT_PORT`. `DMPResponse` is removed (and `pydmp.const.responses` with it, see section 2). The
   exceptions, `ArmResult`, `FaultedZone`, `AuthFailure` and `NakCode` are importable from `pydmp`.
7. **CLI:** `set-zone-bypass`/`set-zone-restore` error text now reads
   `bypass_zone refused by panel (-XU): Unused zone.`, and `--json` errors for a panel refusal add a `code`
   field (`{"ok": false, "error": "…", "code": "XU"}`).
8. **CLI exit codes:** each `DMPError` subclass now exits with its own code ≥ 3 (table in the
   [CLI guide](cli.md#exit-codes)); 1 remains the fallback for any other failure; 2 is click's usage error
   and is never used for a library error. Scripts that tested for exit 1 should test for non-zero or the
   specific code.

The whole exception tree is in the [API reference](../api/reference.md).

### 5. Commands

- **`DMPCommand` and `pydmp.const.commands` removed.** Commands are frozen `CommandSpec`s in
  `pydmp.wire.registry`; build a request with `SPEC.build(**values)`. `DMPPanel`, its entities and
  `DMPTransportSync.request` send only registry requests; hand-written command strings are rejected there.
- **`DMPProtocol.encode_command` removed.** Framing is `pydmp.wire.framing.encode_request`; the panel and
  sync facade take bodies only from `CommandSpec.build`.
- **`DMPPanel._send_command` is removed.** Test stubs that replaced it should run the panel against
  `pydmp.testing.FakePanel` instead (see section 11, "Testing against a panel").
- **Arming always sends three flags.** `!C<areas>,<B><F><I>`; `instant=None` now sends `N` (no instant
  arm). 1.x sent two flags, and the panel then read the CR as the third byte; whether `N` and a missing
  flag behave the same is unconfirmed **[bench]** (protocol open item 3).
- **Arm flags must be `bool`.** `bypass_faulted`, `force_arm` and `instant` (which may also be `None`)
  raise `DMPInvalidParameterError` for any other value, before anything is sent; 1.x sent `Y`/`N` by
  truthiness.
- **Areas are validated as 1-32.** `arm_areas`/`disarm_areas` accept integer areas 1-32 (XR550 maximum)
  with no duplicates and raise `DMPInvalidParameterError` (a `ValueError`) otherwise; `Area(panel, n)`
  accepts 1-32.
- **Unsafe values are rejected client-side.** `!E` selectors other than `001`, output favorites outside
  `F01`-`F20`, door `D00`, user numbers above 9999, profiles above 100 and output modes other than
  `O S P M T` raise `DMPInvalidParameterError`, also from `Output.set_mode`, `Area.arm` and
  `Area.disarm` (validation runs before their `DMPOutputError`/`DMPAreaError` wrapping).

### 6. Outputs

```python title="1.x"
outputs = await panel.get_outputs()  # always outputs 1-4
await outputs[0].turn_on()
print(outputs[0].formatted_number, outputs[0].state)  # "001", "ON"
```

```python
outputs = await panel.get_outputs()  # what the panel lists (?WQ)
await panel.set_output("D01", OutputState.STEADY)
print(outputs[0].selector, outputs[0].state)  # "001", OutputState.STEADY ("S")
```

1. **Outputs are read from the panel.** `get_outputs()` no longer returns outputs 1-4 unconditionally.
   It pages `?WQ` and returns every output the panel lists, in panel order: on-board 001-006, wireless
   450-474 and 480-499, LX-Bus 500+, doors `D01`-`D96`. A panel with no outputs returns `[]`. It needs
   a connection and raises `DMPConnectionError` before `connect()` (1.x returned outputs 1-4 without
   one). Only `get_outputs()` and `refresh()` send `?WQ`; `get_areas()`/`get_zones()` on a new
   connection, `Area.get_state()`/`Zone.get_state()` (and their deprecated `get_state_sync()` shims), the
   CLI's `get-areas`/`get-zones` and the deprecated `update_status()` keep the 1.x `?WA` + `?WB` scope.
   A `?WQ` failure fails `refresh()` as a whole, and with it a `PanelSupervisor` resync of `panel.refresh`.
   The `?WQ` re-send-last paging is still **[bench]** (docs/protocol.md open item 4).
2. **`update_output_status()` is removed.** Call `get_outputs()`, or `refresh()` and read
   `snapshot.outputs`. `DMPPanelSync.update_output_status` is removed too.
3. **One output state vocabulary.** `Output.state` is an `OutputState` (or `None` before the first read)
   whose values are the panel letters: `O` off, `S` steady, `P` pulse, `T` temporal, `W` wink, `a`/`t`
   panic alarm/test. `M` (momentary) is a command mode only; the panel reads it back as `O`. The values
   `ON`, `OF`, `PL`, `TP`, `MO` and `"unknown"` are gone; `const.strings.OUTPUT_STATUS` is keyed by `OutputState`.
   After an accepted `set_output()` or `set_mode()` the live handle takes the read-back letter.
4. **Selectors.** `panel.output()` and `set_output()` take an `int` 1-999 or a selector string `"001"`,
   `"D01"` (door) or `"F05"` (favorite, 01-20). `Output.selector` is the canonical string and
   `Output.number` is `None` for doors and favorites. An invalid selector raises
   `DMPInvalidParameterError`, a `ValueError` (`get_output()` raised `KeyError` in 1.x). The parameter of
   `get_output()` (async and sync) and the second parameter of the `Output` constructor are named `selector`
   (was `number`), `Output.formatted_number` is removed (use `Output.selector`), and `panel.outputs` is keyed
   by the selector string, not an `int`.
5. **Modes are validated before sending.** `set_output()`/`set_mode()` accept `OFF`, `STEADY`, `PULSE`,
   `MOMENTARY` and `TEMPORAL`; anything else raises `DMPInvalidParameterError`. The panel itself accepts
   any letter. `mode` is typed `OutputState`: a letter string such as `"S"` still works at run time
   (`OutputState` is a `StrEnum`), but a strictly type-checked caller passes `OutputState.STEADY`.
6. **`toggle()` needs a known state.** It raises `DMPInvalidParameterError` when the state is `None` or a
   panic state instead of turning the output on. Call `get_outputs()` first.
7. **CLI.** `pydmp set-output` takes a selector (`1`, `001`, `D01`, `F05`) and `on`, `off`, `pulse`,
   `momentary`, `temporal` or `toggle`. Its JSON `output` field is the selector string. `get-outputs
   --json` rows carry `selector`, `number`, `name`, `state` (a letter), `is_on`, `is_off`. New:
   `pydmp silence-alarm` (`!Q000O`; **[bench]**, docs/protocol.md open item 6).

New in 2.0: `DMPPanel.silence_alarm()` (`!Q000O`) and `Output.temporal()`.

### 7. Sync API

```python title="1.x"
from pydmp.panel_sync import DMPPanelSync
```

```python
from pydmp import DMPPanelSync

with DMPPanelSync() as panel:  # its own event loop on a daemon thread
    panel.connect("192.168.1.100", "1", "YOURKEY")
```

1. **`DMPTransportSync.send_command()` is removed.** Build a request from the command registry and call
   `transport.request(request)` (or `expect_ack`/`expect_data`, which raise on a refusal). A `?WA`, `?WB`
   or `?WX` request holds the status cursor for that call only, as `send_command` did. The ignored
   `encrypt_user_code` and `user_code` parameters are gone: no command carries a user code on a remote-key
   session.
2. **The modules `pydmp.panel_sync` and `pydmp.transport_sync` are removed.** Import `DMPPanelSync` and
   `DMPTransportSync` from `pydmp` (or `pydmp.sync`).
3. **The sync API runs on its own thread.** Each `DMPPanelSync`/`DMPTransportSync` owns a private event
   loop on a daemon thread, so it now works inside a running event loop and keeps keep-alive running
   between calls. Callbacks you pass (`on_disconnect`) run on that thread and must not call the sync
   object (doing so raises `RuntimeError`). Call `close()` or use `with` to stop the thread:
   `DMPPanelSync.close()` also detaches status listeners and disconnects (`!V0`), and
   `DMPTransportSync.close()` closes the connection without logging out. `DMPPanelSync.__init__` takes the
   same arguments as `DMPPanel.__init__`. `DMPPanelSync` now has every `DMPPanel` method (`arm_areas`,
   `disarm_areas`, `bypass_zone`, `start_keepalive`, `get_user_codes`, …) except the
   `area()`/`zone()`/`output()` handle getters; use `get_area()`/`get_zone()`/`get_output()`.
4. **Leaving a `with` block closes the sync object.** A `DMPPanelSync` or `DMPTransportSync` cannot be
   reused after its `with` block (every call raises `DMPConnectionError`); create a new one. In 1.x the
   block only disconnected. `DMPTransportSync.disconnect()` no longer hides a malformed logout reply: it
   raises `DMPInvalidResponseError` after closing the connection.
5. **CLI:** `pydmp disarm` accepts a comma-separated area list (`pydmp disarm 1,2`), and its `--json`
   result reports `"areas": [1, 2]` instead of `"area": 1`, like `arm`.

The 1.x entity wrappers `AreaSync`, `ZoneSync` and `OutputSync` still work; their `*_sync` methods are in the
deprecation table above.

### 8. Users and profiles

```python title="1.x"
user = (await panel.get_user_codes())[0]
print(user.number, user.temp_date, user.flags)
```

```python
user = (await panel.get_user_codes())[0]
print(user.number, user.expiration_date, user.active)  # number is an int
```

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
   `None`. `connect()` and `disconnect()` now empty the cache, so after `disconnect()` it raises
   `DMPConnectionError` instead of answering from the previous connection's users.
5. CLI: `get-users`, `get-profiles` and `check-code --json` use the new field names.

### 9. Safety tiers and redaction

```python
panel = DMPPanel(allow_hazardous=True)  # keyword-only; the default False refuses @hazardous methods
```

1. **Hazardous commands need an explicit opt-in.** `DMPPanel`, `DMPPanelSync` and `Session` accept the
   keyword-only `allow_hazardous: bool = False` (read back through the read-only `allow_hazardous` property).
   Methods marked `@hazardous` (`set_clock()` and the user and profile writes, see [New in 2.0](#new-in-20))
   raise `DMPHazardousDisabledError` before sending anything unless it is `True`, and `Session.request` refuses a hazardous request on its own as well.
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
   dropped frame no request owns, only the command root and frame length are logged (`>>> ?P= [14 bytes,
   sensitive]`); the panel's unsolicited `+V` is logged in full, redacted. Anything that parsed pydmp's
   DEBUG output must stop relying on these payloads.

### 10. CLI: the hidden `output` command is removed

`pydmp output <OUTPUT> on|off|pulse|toggle`, hidden and deprecated since 1.x, no longer exists. Use
`pydmp set-output <SELECTOR> <ACTION>` with `--json/-j`; it takes a selector and more actions, and its JSON
`output` field is the selector string (`{"ok": true, "action": "output", "output": "003", "mode": "pulse"}`):
see section 6, entry 7. Scripts that still call `pydmp output` now exit with status 2 and
`No such command 'output'`.

### 11. Older changes (1.x)

**Removed aliases.** These transitional names were kept during 1.x refactors and are removed to keep the public
API consistent:

- `DMPConnection` - use `DMPPanel` (or `DMPTransportSync` for one raw session)
- `DMPConnectionSync` - use `DMPTransportSync`
- `DMPCommandNAK` - use `DMPCommandNAKError`

**Testing against a panel.** `DMPPanel` has no connection fallback and no private send hook to patch. To exercise
the panel in tests, run it against `pydmp.testing.FakePanel`, a protocol-accurate fake panel on a loopback
socket, and script the replies you need:

```python
from pydmp import DMPPanel
from pydmp.testing import FakePanel

with FakePanel() as fake:
    fake.script("!X005", "-XU")  # the next !X005 is refused: Unused zone
    panel = DMPPanel(port=fake.port)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
```
