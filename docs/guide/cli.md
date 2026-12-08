# Command-Line Interface (CLI)

PyDMP ships with a simple CLI for common operations. Install it with:

```bash
pip install pydmp[cli]
```

## Configuration

The CLI expects a YAML file with panel connection details (default: `config.yaml`).

```yaml
panel:
  host: 192.168.1.100
  account: "00001"
  remote_key: "YOURKEY"
```

Global options:
- `--config, -c PATH` - path to YAML file (default: `config.yaml`)
- `--quiet, -q` - reduce logs (WARNING)
- `--debug, -d` - debug logs (overrides other flags)
- `--allow-hazardous` - allow hazardous commands; without it they are refused before any hazardous request is sent (the connection's own login, identity and logout frames still go out; exit 18, see [Safety](safety.md))
- `--show-secrets` - print user codes and PINs instead of `****` (`get-users`, `check-code`) and include area account numbers (`program areas`)
- `--version, -v` - show version and exit
- `--help, -h` - show help

Common option:
- `--json, -j` - output JSON instead of human-readable text (where applicable). For `listen`, `--json` outputs newline-delimited JSON (NDJSON).

## Commands

### Areas & Zones
```bash
pydmp get-areas [--json|-j]
pydmp get-zones [--json|-j]
```
Print areas and zones separately.

### Arm/Disarm
```bash
pydmp arm "1,2,3" [--bypass-faulted|-b] [--force-arm|-f] [--instant|-i/--no-instant] [--json|-j]
pydmp disarm "1,2" [--json|-j]
```
`arm` and `disarm` accept a comma-separated list of areas and send a single `!C` or `!O` command. `arm` always sends three flags; `--instant` sets the third to `Y` (it takes effect only if the panel's Instant Arm option allows it, **[bench]**, protocol open item 3). With `--json`, both report the areas as a list (`{"ok": true, "action": "disarm", "areas": [1, 2]}`).

Keep-alive and status-server attachment are library-only (`DMPPanel`/`DMPPanelSync.start_keepalive`, `attach_status_server`): each CLI command is a one-shot session. Use `pydmp listen` for realtime events.

### Zones
```bash
pydmp set-zone-bypass <ZONE> [--json|-j]
pydmp set-zone-restore <ZONE> [--json|-j]
```
Sends `!X` or `!Y` for a 3-digit zone number (e.g., `005`).

### Outputs
```bash
pydmp set-output <OUTPUT> on|off|pulse|momentary|temporal|toggle [--json|-j]
pydmp silence-alarm [--json|-j]
pydmp get-outputs [--json|-j]
```
`OUTPUT` is an output number (`1` or `001`), a door (`D01`) or a favorite (`F01`-`F20`). `on`, `off`, `pulse`,
`momentary` and `temporal` send one `!Q` mode (`S`, `O`, `P`, `M`, `T`, e.g. `!QD01P`); `toggle` reads the outputs
once first (`?WQ`), then turns an off output on (steady) or an active one off; it fails when the state is unknown
or a panic state. The JSON `output` field is the selector string (`"output": "001"`). `get-outputs --json` rows
carry `selector`, `number`, `name`, `state` (the panel's letter), `is_on` and `is_off`.

`silence-alarm` sends `!Q000O`; the reply on a real panel is still **[bench]** (docs/protocol.md open
item 6).

### Sensor Reset
```bash
pydmp sensor-reset [--json|-j]
```
Sends `!E001`.

### Doors, Keypads & Clock
```bash
pydmp door-access <DOOR> [--json|-j]
pydmp keypad-message <KEYPAD> <TEXT> [--json|-j]
pydmp get-clock [--json|-j]
pydmp --allow-hazardous set-clock [--time YYYY-MM-DDTHH:MM:SS] [--offset-code N] [--json|-j]
```
`door-access` sends `!J<NN>` for a door 1-96. `keypad-message` shows up to 16 characters (sent upper-case) on
keypad 1-16; `""` clears the message. The panel answers `+M` for a keypad that is not installed too, so success
does not prove the message was shown (**[bench]**, protocol reference open item 6). `get-clock` reads the panel
clock (`?EM`); with `--json` it prints `{"ok": true, "clock": {"local_time": ..., "weekday": ..., "offset_code":
...}}`.

`set-clock` is hazardous: without the global `--allow-hazardous` flag it exits with code 18 without sending `?EM`
or `!D` ([Safety](safety.md)). `--time` is the panel-local wall time (default: this computer's local time);
`--offset-code` (0-23) is the `zz` sent; it defaults to the panel's current code, read first, which writes
`--time` unchanged. The panel never stores the code: any other value shifts the time written (protocol
reference "Set time `!D`"). The panel answers `+D` to every `!D` (**[bench]**, open item 6), so check the result
with `pydmp get-clock`.

### Users & Profiles
```bash
pydmp get-users [--json|-j]
pydmp get-profiles [--json|-j]
```
Reads every user (`?P=`) and profile (`?U`) and prints them with named fields; codes and PINs are deobfuscated.
See [Encryption & User Data](encryption.md). Codes and PINs are printed as `****` (also in `check-code --json`)
unless the global `--show-secrets` flag is given: `pydmp --show-secrets get-users`.

`pydmp check-code [--json|-j]` asks for the code or PIN at a hidden prompt. Omit `--code`: a value given as
`--code <value>` is visible in the process list and shell history.

```bash
pydmp --allow-hazardous write-user <N> [--name TEXT] [--profile P ...] [--pin] [--json|-j]
pydmp --allow-hazardous delete-user <N> [--json|-j]
pydmp --allow-hazardous write-profile <N> [--name TEXT] [--arm-areas 1,2] [--access-areas 1,2] [--output-group G] [--json|-j]
pydmp --allow-hazardous forgive-user <N> [--json|-j]
```
These verbs are hazardous ([Safety](safety.md#user-and-profile-writes)): without the global `--allow-hazardous`
flag they exit with code 18 after logging in (the connection's own login, identity and logout frames), before
any user, profile or forgive request is sent. `write-user` changes an existing user: it asks for the new
code at a hidden prompt, twice, and with `--pin` for the new PIN the same way, before contacting the panel; no
option takes a code or PIN, so neither reaches the process list or shell history. Every field not given is
kept, except a stored PIN that is not 4-6 digits: `write_user()` cannot write it back, so such a user needs
`--pin` (exit 16 otherwise, nothing written). The panel may store a PIN other than the one given, or none ([Safety](safety.md#user-and-profile-writes)).
`delete-user` clears a user's code, PIN, profiles and name. `write-profile` changes an existing profile's name,
areas (`""` for none) or output group and keeps the rest, with its schedule and private-door cells packed first;
`--arm-areas "" --access-areas ""` on a profile with no menu options and no audit days clears the profile, and
a profile holding a wireless private door cannot be written. `forgive-user` sends `!E009` for one user.

### System
```bash
pydmp system identity [--json|-j]
pydmp system status [--json|-j]
pydmp system inventory [--json|-j]
```
`identity` shows the MAC, serial, model, firmware level and build date the panel reported at connect (`? ` and
`?ZX1`); `status` shows the `?WS` items (telephone lines, AC power, battery, tamper, printer, wireless) as
Normal, Trouble or Not used; `inventory` shows the counts of programmed areas, zones and users (`?WX`, slow).
With `--json` each prints `{"ok": true, "identity"|"system"|"inventory": {...}}`.

### Programming (read-only)
```bash
pydmp program zones [--json|-j]
pydmp program areas [--json|-j]
pydmp program outputs [--json|-j]
pydmp program devices [--json|-j]
pydmp program output-groups [--json|-j]
pydmp program key-fobs [--json|-j]
pydmp program holidays [--json|-j]
pydmp program output-options [--json|-j]
```
Reads the programming pages (protocol reference "Programming pages"): `zones` lists every programmed zone with
its type, area, armed areas and wireless serial (`?Zl`, one round trip per 2 zones, so a large panel takes a
while); `areas` lists areas with their bad-zones and dual-authority settings (`?Za`); `outputs` lists outputs
and their serial numbers (`?Zi`, walk inferred from firmware, **[bench]** open item 7); `devices` lists doors
and keypads with their access and egress areas (`?ZF`); `output-groups` lists output groups 1-20 that have an
output, with their outputs as sent (`001`, `Dnn`, `Gnn`, `Fnn`; `?ZG`); `key-fobs` lists key fobs with their user,
serial and button actions (`?ZK`); `holidays` lists the programmed holiday slots 1-40 with their class and date
(`?ZH1`, `?ZH2`); `output-options` shows the cutoff outputs, saver temperatures and the output assigned to each
panel condition (`?ZQ`). Nothing is written to the panel. Field meanings are not
yet checked against known programming, and the armed, access and egress areas read mask bit `a-1` as area `a`
(**[bench]**, open items 5 and 7).

With `--json` each prints `{"ok": true, "zones"|"areas"|"outputs"|"devices"|"output_groups"|"key_fobs"|"holidays":
[...], "skipped": <n>}`: one object per row with its typed fields (zone, area, output and device rows also carry a
`fields` object holding every field of the row as sent), and `output-options` prints
`{"ok": true, "output_options": {...}}`. `skipped`
counts malformed rows that were dropped (text mode prints a line when it is not 0); when it is not 0 the list may
be incomplete. The per-area account
number identifies the panel, so it is left out unless the global `--show-secrets` flag is given.

### Discovery
```bash
pydmp discover [--timeout|-t 3] [--bind|-b 0.0.0.0] [--target HOST[:PORT]] [--json|-j]
```
Finds DMP panels on the local network over SDDP (see [Discovery](discovery.md)); it needs no config file and
never connects to a panel. The text form is a table:

```text
                          DMP panels
┏━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━┓
┃ Host         ┃ MAC          ┃ Model ┃ Type               ┃ Max-Age ┃
┡━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━┩
│ 192.168.1.50 │ 000b9402c5a9 │ XR150 │ dmp:security:XR150 │ 90      │
└──────────────┴──────────────┴───────┴────────────────────┴─────────┘
```

With `--json` it prints `{"ok": true, "panels": [{"host": …, "mac": …, "model": …, "sddp_type": …, "max_age":
…, "last_seen": …}]}`. When nothing answers within `--timeout` seconds it prints `No panels found` (`{"ok":
true, "panels": []}`) and exits 0. `--bind` picks the local address (and multicast interface) on a host with
several interfaces. `--target` sends the search to one IPv4 address (port 1902 unless `:PORT` is given) instead of
the multicast group; a host name or a bad port is a usage error (exit 2). Whether a panel
answers a unicast search is **[bench]** (unconfirmed). A socket that cannot be set up exits 19.

### Event History
```bash
pydmp event-history --older <MINUTES> [--newer <MINUTES>] [--door] [--json|-j]
```
Reads the panel's past events from `--older` to `--newer` minutes ago (`?EM`, then `?EI` pages; `--door` reads
the door-access buffer) and prints one line per event, then `<read> of <count> events`. Every event is a
replay. With `--json` it prints `{"ok": true, "count": N, "events": [...]}`, each event as `listen --json`
prints it. The row split and paging are **[bench]** (protocol reference open item 6). See
[Event history](event-history.md).

### Realtime Status Listener
```bash
pydmp listen [--host|-H 127.0.0.1] [--port|-p 5001] [--duration|-t 0] [--json|-j]
```
Starts the S3 listener and prints parsed events. Use `Ctrl+C` to stop or `--duration` to exit after N seconds. With `--json`, each event is printed as a single line of JSON (NDJSON). See [Realtime Status (S3)](realtime-status.md) for more information on event types and parsing.

### MQTT Bridge
```bash
pydmp mqtt
```
Runs the MQTT bridge (`pip install pydmp[mqtt]`; also `pydmp-mqtt --config FILE`) from the config file's `mqtt:` section until `Ctrl+C` or SIGTERM: retained panel state under `pydmp/<account>/…`, with an `availability` topic. See `config.yaml.example` for the section. A config error exits 1; a refused remote key exits 4 without retrying. With `ha_discovery.enabled` it also
publishes Home Assistant MQTT discovery; `pydmp-mqtt --config FILE --purge-ha-discovery` deletes that HA device
(run it with the bridge stopped) and exits. See the [MQTT bridge](mqtt.md) guide for topics and configuration.

## Examples
```bash
# View areas with a custom config and debug logs
pydmp --debug --config panel.yaml get-areas

# Arm area 1 (bypass faulted)
pydmp arm "1" --bypass-faulted

# Arm areas 1 and 2 with instant
pydmp arm "1,2" --instant

# Bypass zone 5, pulse output 3
pydmp set-zone-bypass 5
pydmp set-output 3 pulse

# Fetch users and profiles (JSON)
pydmp get-users --json
pydmp get-profiles --json

# Listen for realtime events on port 6001 for 5 minutes
pydmp listen --port 6001 --duration 300

# Find panels on this network segment
pydmp discover --timeout 5

# JSON stream of events (pipe to jq)
pydmp listen --json --duration 10 | jq
```

## Notes
- Once the config file has loaded, every panel command reports failures as `{"ok": false, "error": "…"}` with `--json` and exits with the code for the failure (see [Exit codes](#exit-codes)); a panel refusal also carries its status token as `code`, e.g. `{"ok": false, "error": "bypass_zone refused by panel (-XU): Unused zone.", "code": "XU"}`. The panel is always disconnected, and `Ctrl+C` stops `listen` cleanly. A config file that exists but cannot be read, parsed or understood prints `Error: …` as text (even with `--json`) and exits 1; usage errors exit 2.
- The CLI uses the same async APIs. Commands serialize on a single connection with built-in rate limiting.
- Some panels accept a blank/placeholder key for `!V2` auth; otherwise configure a valid `remote_key`.
- Only user-code replies (`*P=`) are obfuscated; normal commands/status are plain ASCII.

## Exit codes

| Code | Meaning |
|-----:|---------|
| 0 | Success |
| 1 | Any other failure: a config error, an unexpected error, or a `DMPError` subclass without its own code |
| 2 | Usage error (click), never a library error |
| 3 | `DMPConnectionError` |
| 4 | `DMPAuthenticationError` |
| 5 | `DMPSessionExpiredError` (the panel answered `+V`: session not logged in) |
| 6 | `DMPTimeoutError` |
| 7 | `DMPProtocolError` |
| 8 | `DMPInvalidResponseError` |
| 9 | `DMPCommandError` |
| 10 | `DMPCommandRejectedError` (the panel answered `--`) |
| 11 | `DMPCommandNAKError` |
| 12 | `DMPAreaError` |
| 13 | `DMPArmRefusedError` (faulted zones stopped the arm) |
| 14 | `DMPZoneError` |
| 15 | `DMPOutputError` |
| 16 | `DMPInvalidParameterError` |
| 17 | `DMPUnsupportedFirmwareError` (no row layout for the panel's firmware level) |
| 18 | `DMPHazardousDisabledError`: a hazardous command was refused before any hazardous request was sent (the connection's own login, identity and logout frames still went out); the error reads `refused: <command> is hazardous; re-run with --allow-hazardous` |
| 19 | `DMPDiscoveryError`: `discover` could not create, bind or configure its socket, or send the search |

The most specific class wins: an arm refused for faulted zones exits 13, not 12. Codes are never
renumbered; new exception classes get new codes.
