# Safety

A remote-key (`!V2`) session can do far more than arm and disarm: it can rewrite user codes, set the panel
clock, lock the panel down and erase its programming. pydmp sorts every command into three tiers and makes
the dangerous ones hard to reach by accident.

## The three tiers

1. **Normal.** Everything the panel API exposes by default: status, arming, zone bypass, outputs, sensor
   reset, user and profile reads.
2. **Hazardous (opt-in).** User and profile writes, forgive user and setting the panel clock. A hazardous
   method refuses to run unless the panel was built with `allow_hazardous=True`. The set-time `set_clock()`
   arrived in 2.1; `write_user()`, `delete_user()`, `write_profile()` and `forgive_user()` in 2.6. Lockdown
   (`!E014`) is in this tier too but is not implemented until a capture from a real panel pins its effect
   (protocol reference, open item 10).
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
never logged. The user, profile and forgive-user writes have no MQTT command at all: naming one in
`mqtt.commands.hazardous` fails at load.

## What is marked

The table below is generated from the code: a test fails if it drifts.

<!-- tier-table:start -->
**Hazardous** (need `allow_hazardous=True` / `--allow-hazardous`):

| Method | Command | Wire | CLI verb |
|---|---|---|---|
| `delete_user()` | `write_user` | `!P=` | `delete-user` |
| `forgive_user()` | `forgive_user` | `!E0091` | `forgive-user` |
| `set_clock()` | `set_clock` | `!D` | `set-clock` |
| `write_profile()` | `write_profile` | `!U` | `write-profile` |
| `write_user()` | `write_user` | `!P=` | `write-user` |

**Sensitive** (frames logged by root and length only; secrets masked in `repr` and the CLI):

| Method | Secret fields of the result |
|---|---|
| `check_code()` | `UserCode.code`, `UserCode.pin` |
| `delete_user()` | none (payload rows only) |
| `get_user_codes()` | `UserCode.code`, `UserCode.pin` |
| `get_user_profiles()` | none (payload rows only) |
| `write_user()` | none (payload rows only) |
<!-- tier-table:end -->

## Never sent

These commands have no spec in pydmp's command registry, so `DMPPanel`, `DMPPanelSync`, `Session`,
`DMPTransportSync` and the CLI cannot send them (`Session.request` refuses any request whose spec is not a
registry spec). `pydmp.session.transport.Transport` is the raw socket layer below `Session` and is not
gated: do not use it directly. The list follows the protocol reference's [Do not send](../protocol.md#do-not-send) section:

- any `=` command (programming writes, including the remote key, lockout code, network settings, feature
  keys and MAC/serial);
- `!E004`–`!E007` (initialize users, schedules, zones, areas), `!E008`, `!E010`, `!E011`, `!E014`
  (lockdown), `!E015`–`!E023`, and any other `!E` selector except sensor reset `!E001` and forgive user
  `!E009` (the panel truncates the selector to 8 bits, so `!E257` would run `!E001` and `!E260` would run
  `!E004`);
- `!J00`;
- `!RU`, `!RZ…`, `!RL…`, `!G0`–`!G3`, `!T0`;
- `!I`, `!Na`/`!Ne`/`!No`, `!S…`, `!Z…`, `!K`.

`!D` (set time) is sent only by the hazardous `set_clock()` (2.1), with every field validated client-side: the
panel answers `+D` to anything, so read the clock back with `get_clock()`. `!P=`, `!U` and `!E009` are sent
only by the hazardous writes below, each through one exact registry spec.

## User and profile writes

All four are hazardous and need `allow_hazardous=True` (CLI: `--allow-hazardous`).

- **`write_user(user)`** adds or replaces one user with an `!P=` row that mirrors the `?P=` read row, code, PIN
  and profiles obfuscated with the same keystream ([Encryption & User Data](encryption.md)). On a remote-key
  session the panel skips its own duplicate-code and forbidden-code checks, so pydmp makes them: the code must be
  4-6 digits, not one the panel forbids (0, 984, 6653, 2313, 8144), and not another user's code, checked against
  a full `get_user_codes()` read made just before the write. The read, the check and the write run under one
  lock, so two writes from the same `DMPPanel` never both pass the check; writes from other clients (a keypad,
  Remote Link) cannot be excluded. A user row that cannot be read stops the write, since its code could be the
  duplicate; so does one that did not decode (a code or PIN digit `A`-`E`, or a profile 101-254, which the panel
  never stores), as a row seed mismatch gives (short, lowercase and non-hex keys are open item 5, **[bench]**).
  With no user on the panel there is no row to check the seed against: the write is then refused unless the
  remote key is 8 uppercase hex characters. The PIN is empty or 4-6 digits, but the panel does not always store it: with its feature 6 on it
  derives the PIN from the code, otherwise it keeps the PIN only if one of the user's profiles allows one (menu
  byte 4 bit 2) and clears it if not; read the user back to see the result (**[bench]**, open item 9). Errors
  name the field and the rule, never a code, a PIN or the other user.
- **`delete_user(number)`** reads the user's row first, then writes it back with the code and PIN all `F`, no
  profiles and a blank name; a row that did not decode stops it, since the fill would then store other values.
  Whether the panel still lists a deleted user is not yet checked against a real
  panel (**[bench]**, protocol reference open item 9).
- **`write_profile(profile)`** adds or replaces one profile 1-100 with an `!U` row. Profiles above 100 are
  refused (the panel would desynchronise), and so is profile 0: the panel makes it on read as an all-zero row, so
  a written one never reads back (where an `!U000` lands is open item 9, **[bench]**). A profile with no areas, no menu options and no inactive audit days is
  unpopulated: the panel clears its schedules and stops listing it, which is the only way to remove a profile.
  The models keep only the set schedule and private-door cells, so a write packs them first (whether a cell's
  position matters is open item 9, **[bench]**). Private doors are written as bus devices 1-16 only; a profile
  holding a wireless door (read as `501`-`961`) cannot be written back.
- **`forgive_user(number)`** sends `!E009` for one user 1-9999. User `0000` would clear every user and is
  refused. The panel firmware reads the command as a volatile mask clear; its effect on a real panel is open
  item 10 (**[bench]**).

A user or profile write must carry exactly the fields the panel's firmware level has (`None` for the others);
pydmp invents no value for a missing field. The panel answers `+P`, `+U` or `+E`; `-E` raises
`DMPCommandNAKError` (for `!E009` that reply is Remote Link's reading; the firmware sends only `+E`). After a
user write or delete the cache behind `check_code()` is dropped, even when the reply is lost. A `check_code()`
whose read of the users overlaps a write reads them again; when a write lands during each of three reads it
raises `DMPInvalidResponseError`, never answering `None` from a discarded read. The write rows are logged by
root and length only, and `!P=` and `!U` bodies are redacted.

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
