# PyDMP

**Python library for controlling DMP (Digital Monitoring Products) alarm systems**

[![Checks](https://github.com/amattas/pydmp/actions/workflows/checks.yml/badge.svg)](https://github.com/amattas/pydmp/actions/workflows/checks.yml)
[![Docs Workflow](https://github.com/amattas/pydmp/actions/workflows/docs.yml/badge.svg)](https://github.com/amattas/pydmp/actions/workflows/docs.yml)
[![Pages](https://img.shields.io/badge/docs-GitHub%20Pages-0A7ACC)](https://amattas.github.io/pydmp/)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/amattas/pydmp/blob/main/LICENSE)

PyDMP is a standalone, platform-agnostic Python library for DMP XR-series alarm panels over TCP/IP. It is
async-first (`DMPPanel`) with a blocking facade (`DMPPanelSync`), fully typed (`py.typed`, mypy strict), has no
runtime dependencies, and sends one request at a time as the panel requires.

## Features

- Async and sync panel APIs: areas, zones, outputs, arming, bypass, sensor reset, alarm silence
- Typed replies: every panel refusal raises a typed exception carrying the panel's reply code
- Keep-alive and an optional reconnecting supervisor (`PanelSupervisor`)
- Realtime Serial 3 events (CRC-checked listener, typed events, event-to-state mapping)
- Panel discovery over SDDP
- User codes and profiles, with the panel's obfuscation decoded and secrets redacted in logs
- `pydmp.testing.FakePanel`: a protocol-accurate fake panel for your own tests
- CLI tool (`pydmp[cli]`)
- Platform-independent: not tied to any home automation system

## Panel Compatibility

PyDMP is validated against XR150 v213 firmware evidence; bench confirmation for 2.0 is pending (see
[Panel compatibility](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/compatibility.md)). The same firmware image serves the XR350 and XR550.

## Installation

```bash
pip install pydmp
pip install "pydmp[cli]"   # the command-line tool
```

PyDMP needs Python 3.12 or newer.

## Quick Start

### Async API (Recommended)

```python
import asyncio

from pydmp import AreaState, DMPPanel


async def main():
    panel = DMPPanel()
    await panel.connect("192.168.1.100", "1", "YOUR_KEY")
    try:
        snapshot = await panel.refresh()  # areas (?WA), zones (?WB), outputs (?WQ), system status (?WS)
        for area in snapshot.areas:
            print(area.number, area.name, area.state)

        result = await panel.arm_areas([1], bypass_faulted=True)
        print("armed", result.areas, "bypassed" if result.bypassed else "")
        await panel.disarm_areas([1])

        for zone in panel.zones.values():
            if zone.is_open:
                print(f"Open zone: {zone.number} - {zone.name}")

        if panel.area(1).state is AreaState.ARMED:
            print("Area 1 is armed")
    finally:
        await panel.disconnect()


asyncio.run(main())
```

### Sync API (Simple Scripts)

```python
from pydmp import AreaState, DMPPanelSync

with DMPPanelSync() as panel:  # leaving the block disconnects and stops its thread
    panel.connect("192.168.1.100", "1", "YOUR_KEY")
    panel.arm_areas([1])
    panel.refresh()
    if panel.get_area(1).state is AreaState.ARMED:
        print("Area 1 is armed")
```

`DMPPanelSync` has every `DMPPanel` method except the `area()`/`zone()`/`output()` handle getters (use `get_area()`/`get_zone()`/`get_output()`) as a blocking call. The 1.x `areas[0].arm_sync()` style still
works in 2.x but is deprecated; see [Upgrading to 2.0](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/guide/migration.md).

## API Overview

### Panel

```python
await panel.connect(host, account, remote_key)  # logs in, reads the panel's version and identity
snapshot = await panel.refresh()  # PanelSnapshot; also updates the live Area/Zone/Output handles
identity = panel.identity  # PanelIdentity: mac, serial, model, firmware_level, build_date
await panel.start_keepalive(on_disconnect=print)
await panel.disconnect()
```

### Areas, zones and outputs

```python
from pydmp import OutputState

result = await panel.arm_areas([1, 2], bypass_faulted=False, force_arm=False, instant=False)  # ArmResult
await panel.disarm_areas([1, 2])
await panel.bypass_zone(5)
await panel.restore_zone(5)
await panel.set_output("D01", OutputState.PULSE)  # 3-digit output, door Dnn ([bench], open item 6) or favorite F01-F20
await panel.silence_alarm()
await panel.sensor_reset()

area = panel.area(1)  # one live handle per number, updated by every refresh()
zone = panel.zone(5)
print(area.state, zone.state, zone.is_bypassed)  # AreaState / ZoneState, None until the first refresh()
```

`AreaState` is `ARMED` (`"A"`) or `DISARMED` (`"D"`); the panel reports no away/stay state. On a panel whose
System Arming Type is HSA, Home, Sleep and Away are just the area lists you pass to `arm_areas()` (Home `01`,
Sleep `0102`, Away `010203`); the All/Perimeter mapping is **[bench]** (protocol open item 8).

## Error Handling

Every library error derives from `DMPError`; the tree is:

```
DMPError
├── DMPConnectionError
│   ├── DMPAuthenticationError(reason: AuthFailure)      .requires_reauth -> reason is WRONG_KEY
│   ├── DMPSessionExpiredError                           unsolicited or answered +V
│   └── DMPTimeoutError
├── DMPCommandError(command: str, reply: Reply)          base for every refused command
│   ├── DMPCommandRejectedError                          "--"
│   └── DMPCommandNAKError(code: NakCode)                .text = Remote Link text
│       ├── DMPAreaError
│       │   └── DMPArmRefusedError(faulted_zones)        -CS / -CL
│       ├── DMPZoneError
│       └── DMPOutputError
├── DMPProtocolError
│   ├── DMPInvalidResponseError                          malformed reply/row/frame
│   └── DMPUnsupportedFirmwareError(level)
├── DMPInvalidParameterError(DMPError, ValueError)       field validation, allow-list rejects
├── DMPHazardousDisabledError                            hazardous method without allow_hazardous=True
└── DMPDiscoveryError                                    cannot bind or join the SDDP group
```

All of them are importable from `pydmp` (and `pydmp.exceptions`).

## CLI Overview

`pip install "pydmp[cli]"` installs the `pydmp` command. See the [CLI guide](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/guide/cli.md).

```yaml
# config.yaml
panel:
  host: 192.168.1.100
  account: "1"
  remote_key: "YOUR_KEY"
```

```bash
pydmp get-areas
pydmp get-zones --json
pydmp arm "1,2" --bypass-faulted
pydmp disarm "1,2"
pydmp set-zone-bypass 5
pydmp set-output D01 pulse         # door output: [bench] (open item 6)
pydmp silence-alarm
pydmp system identity
pydmp discover
pydmp listen --json --duration 10
```

## DMP Protocol Details

PyDMP speaks the panel's command protocol on TCP port 2011 (the panel also listens on 2001 and 8011). The
validated wire reference is the [wire protocol](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md); this section
only summarises it.

- A request is `@AAAAA<command>` + CR. The account is exactly 5 characters, right-justified; a space reads as
  `0`, so `    1` and `00001` are equivalent.
- The library sends one request at a time and waits for its reply.
- Areas are `01`–`32` by model (XR150 8, XR350 16, XR550 32).
- `!C` always carries three flags, bypass, force and instant (`!C01,NNN`); the instant flag's effect is
  **[bench]** (open item 3).
- There is no `!S` command: status is read with `?WA` (areas) and `?WB` (zones).
- PyDMP refuses everything the reference lists under "Do not send" and every `=` programming write.

| Wire (after `@AAAAA`) | Purpose | Replies | Reference |
|---|---|---|---|
| `!V2<KEY8>` | Log in (key right-padded with spaces to 8) | `+V0…`/`+V1…`; `-VC` `-VA` `-VB` `-VU` | [Login `!V2`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#login-v2) |
| `!V0` | Log out | `+V` | [Logout `!V0`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#logout-v0) |
| `!H` | Keep-alive | `*H` | [Keep-alive `!H`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#keep-alive-h) |
| `? ` | Firmware version and model | `* …` | [Version](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#version--) |
| `?ZX1` | MAC and serial | `*ZX1…` | [Identity `?ZX1`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#identity-zx1) |
| `?WS` | System status | `*WS…` | [System status `?WS`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#system-status-ws) |
| `?WX` | Programmed object counts (slow) | `*WX1…` | [Inventory `?WX`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#inventory-wx) |
| `?WA<aa>` | Areas, from `01` | `*WA` rows `--`; done at `*WA--` | [Areas `?WA<aa>`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#areas-waaa) |
| `?WB**Y001`, then `?WB` | Zones | `*WB` records `-`; done at `*WB-` | [Zones `?WB`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#zones-wb) |
| `?WQ<sss>` | Outputs, from `001` | `*WQ` rows `---` | [Outputs `?WQ<sss>`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#outputs-wqsss) |
| `!C<AA>[<AA>…],<B><F><I>` | Arm | `+C` `+CB` `+CF`; `-CA`; `-CS`/`-CL` + faulted zones; `--` (status gate, meaning not established **[bench]**) | [Arm `!C`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#arm-c) |
| `!O<AA>[<AA>…]` | Disarm | `+O`; `-OA`; `-OO` | [Disarm `!O`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#disarm-o) |
| `!X<ZZZ>` | Bypass zone | `+X`; `-XU`; `-XP` | [Zone bypass / reset](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#zone-bypass--reset-x-y) |
| `!Y<ZZZ>` | Reset (restore) zone | `+Y`; `-YU` | [Zone bypass / reset](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#zone-bypass--reset-x-y) |
| `!Q<SSS><M>` | Set output (`M` = `O` `S` `P` `M` `T`) | `+Q`; `-Q` invalid selector; door selectors `Dnn` **[bench]** (open item 6) | [Outputs `!Q`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#outputs-q) |
| `!Q000O` | Silence alarm | `+Q` **[bench]** (open item 6) | [Outputs `!Q`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#outputs-q) |
| `!E001` | Sensor reset | `+E` | [Sensor reset `!E001`](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#sensor-reset-e001) |
| `?P=<NNNN>` | User codes (obfuscated rows) | `*P=` rows `----` | [`?P=` user codes](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#pnnnn-user-codes) |
| `?U<NNN>` | Profiles 000–100 | `*U` rows `----` | [`?U` profiles](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/protocol.md#unnn-profiles) |

## Architecture

```
pydmp/
├── wire/          # Pure: request specs (the allow-list registry), framing, typed replies, page decoders
├── session/       # TCP transport, Session (one request at a time, cursor locks), keep-alive, PanelSupervisor
├── panel/         # DMPPanel: connect, refresh, control, users, events
├── entities/      # Area, Zone and Output handles and the registry
├── model/         # Frozen values: states, snapshots, identity, results, user records
├── events/        # Serial 3: frame check, typed events, DMPStatusServer, apply_event
├── discovery/     # SDDP: discover(), SddpListener, DiscoveredPanel
├── sync/          # DMPPanelSync, DMPTransportSync, DMPStatusServerSync; deprecated *Sync shims
├── testing/       # FakePanel, Scenario, S3Client, FakeSddpPanel
├── cli/           # The pydmp command (pydmp[cli])
├── const/         # Event types and display strings
├── crypto.py      # ?P= row obfuscation
├── safety.py      # @hazardous / @sensitive tiers
├── exceptions.py  # The DMPError tree
└── _compat.py     # The deprecation decorator
```

## Security Considerations

- The remote key, user codes and PINs are never logged; DEBUG frame logs redact them.
- Every request is built from a validated, allow-listed command spec; nothing else reaches the panel.
- Hazardous commands need `allow_hazardous=True` (CLI: `--allow-hazardous`); see the
  [safety guide](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/guide/safety.md).
- Serial 3 frames are not authenticated (the CRC only detects corruption): restrict the listener with firewall
  rules or bind it to the interface facing the panel.

## Development

```bash
git clone https://github.com/amattas/pydmp.git
cd pydmp
pip install -e ".[dev]"
pre-commit install

ruff check . && ruff format --check .
python -m mypy
python -m pytest -q               # enforces the branch-coverage floor in pyproject.toml
python -m pytest -q --no-cov tests/test_entities.py   # a partial run without the coverage gate
```

Ruff reads its configuration from `ruff.toml` (`line-length = 120`, `target-version = "py312"`).

## Documentation

Hosted at https://amattas.github.io/pydmp/: getting started, CLI, realtime status, discovery, safety tiers,
user data, [upgrading to 2.0](https://github.com/amattas/pydmp/blob/2.0.0-rc1/docs/guide/migration.md), the wire protocol and the API reference.

```bash
pip install -e ".[docs]" -r requirements-docs.txt
pydoc-markdown -I src -p pydmp > docs/api/reference.md
zensical serve
```

Versioned docs are rebuilt from `main` and the release tags and pushed to the `gh-pages` branch (served by
GitHub Pages) on every push to `main` and after each release: `dev` tracks `main`, each `X.Y` shows the newest
stable `X.Y.Z` release, and `latest` (the default) points at the highest stable release.

## Contributing

Contributions are welcome. Please fork the repository, create a feature branch, write a failing test first,
make sure all checks pass and open a pull request.

## License

Apache License 2.0 - see [LICENSE](https://github.com/amattas/pydmp/blob/main/LICENSE) file for details.

## Future Enhancements

### Emergency Triggers
Emergency events (Panic, Fire, Police, Medical) are not implemented. In the reference implementation they are
triggered by pulsing configurable output relays rather than by dedicated panel commands: configure which
output corresponds to each emergency type and pulse it (`!Q<SSS>P`, `panel.set_output(selector,
OutputState.PULSE)`). This may be added in a future version.

## Disclaimer

This is an independent project and is not affiliated with, endorsed by, or associated with Digital Monitoring
Products (DMP).

## Support

- Issues: https://github.com/amattas/pydmp/issues
- Discussions: https://github.com/amattas/pydmp/discussions
