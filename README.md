# PyDMP

**Python library for controlling DMP (Digital Monitoring Products) alarm systems**

[![Checks](https://github.com/amattas/pydmp/actions/workflows/checks.yml/badge.svg)](https://github.com/amattas/pydmp/actions/workflows/checks.yml)
[![Docs Workflow](https://github.com/amattas/pydmp/actions/workflows/docs.yml/badge.svg)](https://github.com/amattas/pydmp/actions/workflows/docs.yml)
[![Pages](https://img.shields.io/badge/docs-GitHub%20Pages-0A7ACC)](https://amattas.github.io/pydmp/)
[![Python](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

PyDMP is a standalone, platform-agnostic Python library for interfacing with DMP alarm panels via TCP/IP. It provides both asynchronous and synchronous APIs with full type hints, comprehensive error handling, and automatic rate limiting.

> Status: Work in progress — under active development. Interfaces and CLI commands may change between releases.

## Features

- Low-level protocol communication with DMP panels
- High-level abstractions (panels, areas, zones, outputs)
- Both sync and async APIs with automatic rate limiting
- Full type hints and comprehensive error handling
- LFSR encryption for user codes
- CLI tool for command-line control
- Platform-independent — not tied to any home automation system

## Panel Compatibility

PyDMP has been fully tested with the **DMP XR150** panel. Other DMP panels using the same TCP/IP protocol should work, but have not been extensively tested.

**For detailed compatibility information**, see the [Panel Compatibility](https://amattas.github.io/pydmp/latest/compatibility/) documentation, which includes:
- Tested panel models and firmware versions
- Feature compatibility matrices
- Network topology compatibility
- Community compatibility reports
- How to report compatibility with your panel

## Installation

```bash
pip install pydmp
```

### CLI Tool Installation

For the command-line interface:

```bash
pip install pydmp[cli]
```

### Development Installation

For development with tests:

```bash
pip install -e ".[dev]"
```

## CLI Overview

PyDMP includes a CLI for common operations. See the [full guide](https://amattas.github.io/pydmp/latest/guide/cli/).

- Global options
  - `--config, -c PATH` — path to YAML file (default: `config.yaml`)
  - `--quiet, -q` — reduced logging (WARNING)
  - `--debug, -d` — debug logging (overrides other flags)
  - `--version, -v` — show version and exit
  - `--help, -h` — show help

- Common option
  - `--json, -j` — JSON output where supported (for `listen`, outputs NDJSON)

- Command sections
  - Panel Control: `arm`, `disarm`, `sensor-reset`
  - Status & Query: `get-areas`, `get-zones`, `get-outputs`, `get-users`, `get-profiles`, `check-code`
  - Zones: `set-zone-bypass`, `set-zone-restore`
  - Outputs: `output`, `set-output`
  - Realtime: `listen`

## Development: Formatting with pre-commit

This repository uses Ruff for linting and formatting (`ruff check` + `ruff format`). To avoid formatting failures in CI, install and enable pre‑commit hooks:

```bash
pip install -e ".[dev]"           # installs ruff and pre-commit
pre-commit install                 # installs the git hook
pre-commit run -a                  # optional: format all files once
```

Ruff reads its configuration from `ruff.toml` (`line-length = 120`, `target-version = "py312"`).

## Quick Start

### Async API (Recommended)

```python
import asyncio
from pydmp import DMPPanel


async def main():
    panel = DMPPanel()
    await panel.connect("192.168.1.100", "00001", "YOUR_KEY")

    # Arm/disarm area
    areas = await panel.get_areas()
    await areas[0].arm(bypass_faulted=True)  # Optional flags; instant can be set too
    await areas[0].disarm()

    # Check status (raw codes: A/D/S)
    state = await areas[0].get_state()
    if state == "A":
        print("Armed (Away)")

    # Check zones (raw codes: N/O/S/X/L/M)
    zones = await panel.get_zones()
    for zone in zones:
        if zone.is_open:
            print(f"Open zone: {zone.number} - {zone.name}")

    await panel.disconnect()


asyncio.run(main())
```

### Sync API (Simple Scripts)

```python
from pydmp import DMPPanelSync

with DMPPanelSync() as panel:  # leaving the block disconnects and stops its thread
    panel.connect("192.168.1.100", "00001", "YOUR_KEY")
    panel.arm_areas([1])

    panel.update_status()
    if panel.get_area(1).state == "A":
        print("Armed (Away)")
```

`DMPPanelSync` has every `DMPPanel` method as a blocking call. The 1.x `areas[0].arm_sync()` style still
works in 2.x but is deprecated; see the migration guide ("Deprecated in 2.0, removed in 3.0").

## API Documentation

### Panel Control

```python
# Connect to panel (side-effect free)
await panel.connect(host, account, remote_key)

# Get entities
areas = await panel.get_areas()  # List[Area]
zones = await panel.get_zones()  # List[Zone]
outputs = await panel.get_outputs()  # List[Output]

# Update status (explicit)
await panel.update_status()

# Disconnect
await panel.disconnect()
```

### Area Control

```python
area = await panel.get_area(1)

# Arming (no user code required)
await area.arm()
await area.arm(bypass_faulted=True)  # Bypass faulted zones
await area.arm(force_arm=True)  # Force arm bad zones
await area.disarm()  # No user code sent to panel

# Status
state = area.state  # AreaState enum
is_armed = area.is_armed
is_disarmed = area.is_disarmed
```

### Zone Control

```python
zone = await panel.get_zone(1)

# Zone operations
await zone.bypass()
await zone.restore()

# Status
state = zone.state  # ZoneState enum
is_open = zone.is_open
is_bypassed = zone.is_bypassed
has_fault = zone.has_fault
```

### Output Control

```python
output = await panel.get_output(1)

# Output operations
await output.turn_on()
await output.turn_off()
await output.pulse()
await output.toggle()

# Status
state = output.state  # OutputState enum
is_on = output.is_on
```

## Breaking Changes

Recent cleanup removed temporary compatibility aliases and shims. Update your code as follows:

- Replace `DMPConnection` with `DMPPanel` (or `DMPTransportSync` for one raw session).
- Replace `DMPConnectionSync` with `DMPTransportSync`.
- Use `DMPCommandNAKError` (the `DMPCommandNAK` alias was removed).
- 2.0 removes `DMPProtocol`, `DMPTransport` and the private `_send_command`; every panel refusal raises a
  typed `DMPCommandNAKError` subclass. See the [migration guide](docs/guide/migration.md).
- To test against a panel, use `pydmp.testing.FakePanel` and script the replies you need:

```python
from pydmp import DMPPanel
from pydmp.testing import FakePanel

with FakePanel() as fake:
    fake.script("!X005", "-XU")  # the next !X005 is refused: Unused zone
    panel = DMPPanel(port=fake.port)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
```

## CLI Usage

### Configuration

Create a `config.yaml` file:

```yaml
panel:
  host: 192.168.1.100
  account: "00001"
  remote_key: "YOUR_KEY"
```

JSON output

- Most commands support `--json` to emit machine-readable JSON. The default output is a human-friendly table/message format. The `listen` command streams newline-delimited JSON (NDJSON) when `--json` is provided.

### Commands

```bash
# Get areas and zones
pydmp get-areas
pydmp get-zones

# Arm area(s)
pydmp arm "1,2"

# Disarm area(s) (no user code needed)
pydmp disarm "1,2"

# Zone control
pydmp set-zone-bypass 5
pydmp set-zone-restore 5

# Output control
pydmp set-output 1 on
pydmp set-output 2 off
pydmp set-output 3 pulse
pydmp set-output 4 toggle

# JSON output examples
pydmp get-areas --json
pydmp get-users --json
pydmp get-profiles --json
pydmp listen --json --duration 10 | jq
```

## DMP Protocol Details

### Connection
- **Protocol**: TCP/IP
- **Port**: 2011 (default)
- **Format**: `@[ACCOUNT][COMMAND]\r`
- **Account**: 5 digits, left-padded (e.g., `00001`)
- **Rate Limit**: 0.3s minimum between commands

### Command Format Notes
- **[AA]**: 2-digit area number (01-08)
- **[ZZZ]**: 3-digit zone number (001-999)
- **[NNN]**: 3-digit output number (001-999)
- **[B]**: Bypass faulted zones (Y/N)
- **[F]**: Force arm (Y/N)
- **[M]**: Output mode (O=Off, P=Pulse, S=Steady, M=Momentary)

### Core Commands

| Command | Description | Format |
|---------|-------------|--------|
| `!V2[KEY]` | Authenticate | `@[ACCT]!V2[KEY]\r` |
| `!V0` | Drop connection | `@[ACCT]!V0\r` |
| `!S` | Get status | `@[ACCT]!S\r` |
| `?WB**Y001` | Get zone/area status | `@[ACCT]?WB**Y001\r` |
| `!O[AA]` | Disarm area | `@[ACCT]!O01\r` |
| `!C[AA],[B][F]` | Arm area | `@[ACCT]!C01,NN\r` |
| `!X[ZZZ]` | Bypass zone | `@[ACCT]!X005\r` |
| `!Y[ZZZ]` | Restore zone | `@[ACCT]!Y005\r` |
| `!Q[NNN][M]` | Set output | `@[ACCT]!Q001P\r` |

## Architecture

```
pydmp/
├── wire/                # Request specs (registry), framing, typed replies, page parsers
├── session/             # TCP transport and Session (typed request/reply, cursor locks)
├── panel/               # Async panel controller (DMPPanel)
├── entities/            # Area, Zone and Output handles
├── model/               # Result types (ArmResult, FaultedZone)
├── sync/                # DMPPanelSync, DMPTransportSync, DMPStatusServerSync (private loop thread); deprecated *Sync wrappers
├── _compat.py           # The deprecation decorator
├── crypto.py            # LFSR obfuscation of user codes
├── events/              # Serial 3 realtime events: frame check, typed events, listener, apply_event
├── user.py              # User code model
├── profile.py           # User profile model
├── testing/             # FakePanel: protocol-accurate fake panel for tests
├── const/               # Constants (states, types, commands)
├── exceptions.py        # Exception hierarchy
└── cli/                 # CLI tool (pydmp[cli])
```

## Error Handling

PyDMP provides a comprehensive exception hierarchy:

```python
from pydmp.exceptions import (
    DMPError,  # Base exception
    DMPConnectionError,  # Connection issues
    DMPAuthenticationError,  # Auth failed
    DMPSessionExpiredError,  # The panel answered +V: session not logged in
    DMPTimeoutError,  # Operation timeout
    DMPProtocolError,  # Protocol errors
    DMPInvalidResponseError,  # Undecodable or mismatched reply
    DMPCommandError,  # Base of every refused command (.command, .reply)
    DMPCommandRejectedError,  # The panel answered "--"
    DMPCommandNAKError,  # Refused with a "-" token (.code, .text)
    DMPAreaError,  # Area command refused
    DMPArmRefusedError,  # Arm refused for faulted zones (.faulted_zones)
    DMPZoneError,  # Zone command refused
    DMPOutputError,  # Output command refused
)
```

## Security Considerations

- Never log credentials or keys
- Validate all inputs (account: 5 digits, zone: 1-999, code: 4-6 digits)
- Don't expose sensitive info in errors
- Support TLS if panel allows
- Rate limit commands (0.3s minimum)

## Development

```bash
# Clone repository
git clone https://github.com/amattas/pydmp.git
cd pydmp

# Install dev dependencies
pip install -e ".[dev]"

# Run tests
pytest

# Coverage: every pytest run reports it and enforces fail_under from pyproject.toml

# Format code
ruff format .

# Type checking
python -m mypy

# Linting
ruff check .
```

## Documentation

Online docs (Zensical) include concepts, realtime status (S3), encryption details, and full API reference.
Hosted: https://amattas.github.io/pydmp/

- Build locally:

```bash
pip install -e ".[docs]" -r requirements-docs.txt
pydoc-markdown -I src -p pydmp > docs/api/reference.md
zensical serve
```

- Versioned docs are rebuilt from `main` and the release tags and pushed to the `gh-pages` branch (served by GitHub Pages) on every push to `main` and after each release: `dev` tracks `main`, each `X.Y` shows the newest stable `X.Y.Z` release, and `latest` (the default) points at the highest stable release.

## Testing

PyDMP includes comprehensive unit tests for core functionality:

```bash
# Run all tests
pytest

# Run specific test file
pytest tests/test_protocol.py

# Skip the coverage gate for a partial run
pytest --no-cov tests/test_protocol.py
```

## Contributing

Contributions are welcome! Please:

1. Fork the repository
2. Create a feature branch
3. Write tests for new functionality
4. Ensure all tests pass
5. Submit a pull request

## License

Apache License 2.0 - see [LICENSE](LICENSE) file for details.

## Future Enhancements

### Emergency Triggers
Emergency events (Panic, Fire, Police, Medical) are not yet implemented. In the reference implementation, these are triggered by pulsing configurable output relays rather than sending dedicated panel commands. For example:
- Configure which output number corresponds to each emergency type
- Trigger emergency by pulsing that output: `!Q[output]P`

This functionality may be added in a future version.

## Disclaimer

This is an independent project and is not affiliated with, endorsed by, or associated with Digital Monitoring Products (DMP).

## Support

- Issues: https://github.com/amattas/pydmp/issues
- Discussions: https://github.com/amattas/pydmp/discussions
