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
returned), and a closed socket raises `DMPConnectionError`; in both cases the transport closes itself.
Requests no longer wait an extra second each, so a full status scan is several times faster. `DMPTransport`
is now an alias of the internal transport and leaves the public API later in 2.0.

## Removed Aliases

- `DMPConnection` - use `DMPTransport`
- `DMPConnectionSync` - use `DMPTransportSync`
- `DMPCommandNAK` - use `DMPCommandNAKError`

These were transitional names kept during refactors and are now removed to keep the public API consistent.

## Panel Command Shim Removed

`DMPPanel` no longer falls back to a connection object that implements a `send_command(...)` coroutine. The panel always uses its configured `DMPTransport` and `DMPProtocol` to encode and send bytes.

If you previously injected a stub connection with a `send_command` for tests, update your tests to either:

- Patch `panel._send_command` to route through your stub, or
- Provide a lightweight fake `DMPTransport`/`DMPProtocol` if you want to exercise encoding/decoding.

Example (tests):

```python
panel = DMPPanel()
panel._connection = FakeConnection()
panel._send_command = panel._connection.send_command
```

## Notes on Legacy Fields

The user code model (`UserCode`) still includes `temp_date` and `exp_date` as legacy fields for clarity, in addition to the clarified `start_date` and `end_date`. These are not aliases and remain available.
