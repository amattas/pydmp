# Safety

A remote-key (`!V2`) session can do far more than arm and disarm: it can rewrite user codes, set the panel
clock, lock the panel down and erase its programming. pydmp sorts every command into three tiers and makes
the dangerous ones hard to reach by accident.

## The three tiers

1. **Normal.** Everything the panel API exposes by default: status, arming, zone bypass, outputs, sensor
   reset, user and profile reads.
2. **Hazardous (opt-in).** User and profile writes, lockdown, forgive user and setting the panel clock. A
   hazardous method refuses to run unless the panel was built with `allow_hazardous=True`. The first, the
   set-time `set_clock()`, arrived in 2.1; 2.0 has none.
3. **Never implemented.** Initialize (`!E004`–`!E007`), firmware and Z-Wave transfer, and every `=`
   programming write. pydmp has no way to build these commands.

## The opt-in

```python
from pydmp import DMPPanel, DMPPanelSync

panel = DMPPanel(allow_hazardous=True)  # async
sync_panel = DMPPanelSync(allow_hazardous=True)  # blocking
```

`allow_hazardous` is keyword-only, defaults to `False` and is fixed for the object's lifetime (read it back
with the `allow_hazardous` property). Without it, a hazardous method raises `DMPHazardousDisabledError`
before it validates its arguments, checks the connection or sends a byte. The error's `command` attribute
names the refused command; the message never contains arguments or request bodies.

The check is made twice: by the `@hazardous` decorator on the method, and again by `Session.request` for
every hazardous request, so a method that forgot its decorator still cannot send. `Session` takes the same
keyword-only `allow_hazardous` argument; a `DMPPanel` passes its own value to every session it opens,
including reconnects.

`Session.request` (and `DMPTransportSync.request`, which delegates to it) also refuses any request whose
spec is not one of pydmp's own command-registry specs. A hand-built `CommandSpec`, or a copy of a registry
spec, raises `DMPInvalidParameterError` and sends nothing.

On the command line, pass the global `--allow-hazardous` flag (`pydmp --allow-hazardous <verb>`). A refused
command exits with code 18 and reports
`refused: <command> is hazardous; re-run with --allow-hazardous` (see [CLI exit codes](cli.md#exit-codes)).

The MQTT bridge (`pip install pydmp[mqtt]`) runs no command until `mqtt.commands.enabled: true`, and a
hazardous command only when it is named in `mqtt.commands.hazardous` (for example `[set_clock]`): naming one
does not open the others. A `@sensitive` method is never exposed as an MQTT command, and command payloads are
never logged.

## What is marked

The table below is generated from the code: a test fails if it drifts.

<!-- tier-table:start -->
**Hazardous** (need `allow_hazardous=True` / `--allow-hazardous`):

| Method | Command | Wire | CLI verb |
|---|---|---|---|
| `set_clock()` | `set_clock` | `!D` | `set-clock` |

**Sensitive** (frames logged by root and length only; secrets masked in `repr` and the CLI):

| Method | Secret fields of the result |
|---|---|
| `check_code()` | `UserCode.code`, `UserCode.pin` |
| `get_user_codes()` | `UserCode.code`, `UserCode.pin` |
| `get_user_profiles()` | none (payload rows only) |
<!-- tier-table:end -->

## Never sent

These commands have no spec in pydmp's command registry, so `DMPPanel`, `DMPPanelSync`, `Session`,
`DMPTransportSync` and the CLI cannot send them (`Session.request` refuses any request whose spec is not a
registry spec). `pydmp.session.transport.Transport` is the raw socket layer below `Session` and is not
gated: do not use it directly. The list follows the protocol reference's [Do not send](../protocol.md#do-not-send) section:

- any `=` command (programming writes, including the remote key, lockout code, network settings, feature
  keys and MAC/serial);
- `!E004`–`!E007` (initialize users, schedules, zones, areas), `!E008`, `!E009` (forgive user), `!E010`,
  `!E011`, `!E014` (lockdown), `!E015`–`!E023`, and any other `!E` selector except sensor reset `!E001`
  (the panel truncates the selector to 8 bits, so `!E257` would run `!E001` and `!E260` would run `!E004`);
- `!J00`;
- `!RU`, `!RZ…`, `!RL…`, `!G0`–`!G3`, `!T0`;
- `!P=`, `!U`, `!I`, `!Na`/`!Ne`/`!No`, `!S…`, `!Z…`, `!K`.

User and profile writes (`!P=`, `!U`), lockdown and forgive user are planned as hazardous methods; until
then they stay on this list. `!D` (set time) is sent only by the hazardous `set_clock()` (2.1), with every
field validated client-side: the panel answers `+D` to anything, so read the clock back with `get_clock()`.

## Secrets in logs and output

- **Wire logging.** Every frame pydmp logs (at DEBUG) passes through one redaction function: the remote key
  after `!V2`, `?P=` user rows (`*P=`), `?U` profile rows (`*U`), the programming pages `*ZZ`, `*ZI` and
  `*Zn`, and the user and profile write bodies `!P=` and `!U` are replaced by `<redacted>`.
- **Sensitive calls.** Inside `get_user_codes()`, `get_user_profiles()` and `check_code()` (the methods
  marked `@sensitive`), and for every secret-bearing command, a frame is logged by direction, command root
  and length only, for example `>>> ?P= [14 bytes, sensitive]`. A dropped frame that no request owns is
  logged the same way, as `<no root>` when it does not start with a command root; the panel's unsolicited
  `+V` (session ended) carries no secret and is logged in full, redacted.
- **Values.** `UserCode.code` and `UserCode.pin` never appear in `repr()` or in the default `to_dict()`.
  Exceptions name the command and status token, never a request or reply body.
- **CLI.** `pydmp get-users` and `pydmp check-code` print codes and PINs as `****`, in text and in `--json`
  output. Pass the global `--show-secrets` flag (`pydmp --show-secrets get-users`) to print them.
- **`check_code()`** compares the code locally against the users read from the panel: no command carries a
  user code on a remote-key session, so the code you pass never reaches the wire.
