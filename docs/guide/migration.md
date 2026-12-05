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
is now an alias of the internal transport and leaves the public API later in 2.0.

### Typed command registry

- **`DMPCommand` and `pydmp.const.commands` removed.** Commands are frozen `CommandSpec`s in
  `pydmp.wire.registry`; build a request with `SPEC.build(**values)`. `DMPPanel`, its entities and
  `DMPTransportSync.send_command` send only registry requests; hand-written command strings are rejected
  there. `DMPTransport.send_and_receive` still writes raw frames until it leaves the public API later in
  2.0.
- **`DMPProtocol.encode_command` removed.** Framing is `pydmp.wire.framing.encode_request`; the panel and
  sync facade take bodies only from `CommandSpec.build`.
- **`DMPPanel._send_command` takes one `Request`.** Test stubs that replace it now receive a
  `pydmp.wire.spec.Request` (read `request.body` for the wire text) instead of `(command, **kwargs)`.
- **`DMPTransportSync.send_command` takes a `Request`.** Replace `send_command(DMPCommand.X.value,
  **kwargs)` with `send_command(registry.X.build(**values))`.
- **Arming always sends three flags.** `!C<areas>,<B><F><I>`; `instant=None` now sends `N`. 1.x sent two
  flags, and the panel then read the CR as the third byte. Whether `N` and a missing flag behave the same
  is unconfirmed (**[bench]**, protocol open item 3).
- **Arm flags must be `bool`.** `bypass_faulted`, `force_arm` and `instant` (which may also be `None`)
  raise `DMPInvalidParameterError` for any other value, before anything is sent; 1.x sent `Y`/`N` by
  truthiness.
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
  `O S P M T` raise `DMPInvalidParameterError`, also from `Output.set_mode`, `Area.arm` and
  `Area.disarm` (validation runs before their `DMPOutputError`/`DMPAreaError` wrapping).

## Removed Aliases

- `DMPConnection` - use `DMPTransport`
- `DMPConnectionSync` - use `DMPTransportSync`
- `DMPCommandNAK` - use `DMPCommandNAKError`

These were transitional names kept during refactors and are now removed to keep the public API consistent.

## Panel Command Shim Removed

`DMPPanel` no longer falls back to a connection object that implements a `send_command(...)` coroutine. The panel always uses its configured `DMPTransport` to send registry requests framed by `pydmp.wire.framing.encode_request`, and its `DMPProtocol` to decode replies.

If you previously injected a stub connection with a `send_command` for tests, update your tests to either:

- Patch `panel._send_command` to route through your stub; from 2.0 the stub takes one
  `pydmp.wire.spec.Request` (see "Typed command registry" above), or
- Provide a lightweight fake `DMPTransport`/`DMPProtocol` if you want to exercise encoding/decoding.

Example (tests):

```python
panel = DMPPanel()
panel._connection = FakeConnection()
panel._send_command = panel._connection.send_command
```

## Notes on Legacy Fields

The user code model (`UserCode`) still includes `temp_date` and `exp_date` as legacy fields for clarity, in addition to the clarified `start_date` and `end_date`. These are not aliases and remain available.
