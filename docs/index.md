# PyDMP

PyDMP is a platform-agnostic Python library for controlling DMP (Digital
Monitoring Products) alarm panels over TCP/IP — dual async/sync APIs,
high-level panel/area/zone abstractions, built-in rate limiting, and real-time
S3 event handling. No vendor lock-in.

<div class="pd-cards">
  <a class="pd-card" href="guide/getting-started/">
    <span class="pd-card-kicker">Guide</span>
    <span class="pd-card-title">Getting started</span>
    <span class="pd-card-desc">Installation, connecting to a panel, and the command flow.</span>
  </a>
  <a class="pd-card" href="guide/cli/">
    <span class="pd-card-kicker">Guide</span>
    <span class="pd-card-title">CLI</span>
    <span class="pd-card-desc">Drive panels from the command line with the bundled CLI.</span>
  </a>
  <a class="pd-card" href="guide/realtime-status/">
    <span class="pd-card-kicker">Guide</span>
    <span class="pd-card-title">Realtime status (S3)</span>
    <span class="pd-card-desc">Run the S3 status server and parse live panel events.</span>
  </a>
  <a class="pd-card" href="guide/discovery/">
    <span class="pd-card-kicker">Guide</span>
    <span class="pd-card-title">Discovery</span>
    <span class="pd-card-desc">Find Ethernet-connected panels on the local network over SDDP.</span>
  </a>
  <a class="pd-card" href="guide/safety/">
    <span class="pd-card-kicker">Guide</span>
    <span class="pd-card-title">Safety tiers</span>
    <span class="pd-card-desc">Hazardous commands, the explicit opt-in, and what is redacted.</span>
  </a>
  <a class="pd-card" href="guide/encryption/">
    <span class="pd-card-kicker">Guide</span>
    <span class="pd-card-title">Encryption &amp; user data</span>
    <span class="pd-card-desc">User code decryption and remote key behavior.</span>
  </a>
  <a class="pd-card" href="guide/migration/">
    <span class="pd-card-kicker">Guide</span>
    <span class="pd-card-title">Upgrading to 2.0</span>
    <span class="pd-card-desc">Every 1.x to 2.0 change, with a checklist for integrations.</span>
  </a>
  <a class="pd-card" href="compatibility/">
    <span class="pd-card-kicker">Reference</span>
    <span class="pd-card-title">Panel compatibility</span>
    <span class="pd-card-desc">The evidence behind each panel and feature, and how to report yours.</span>
  </a>
  <a class="pd-card" href="protocol/">
    <span class="pd-card-kicker">Reference</span>
    <span class="pd-card-title">Wire protocol</span>
    <span class="pd-card-desc">The validated command, event and discovery protocols.</span>
  </a>
  <a class="pd-card" href="api/reference/">
    <span class="pd-card-kicker">Reference</span>
    <span class="pd-card-title">API reference</span>
    <span class="pd-card-desc">Panel, entities, protocol, and the S3 server — generated from docstrings.</span>
  </a>
</div>

## Installation

```bash
pip install pydmp
# CLI
pip install pydmp[cli]
# Docs tooling (to build the API reference locally)
pip install pydmp[docs]
```

## Quick Start (Async)

```python
import asyncio
from pydmp import DMPPanel, OutputState


async def main():
    panel = DMPPanel()
    await panel.connect("192.168.1.100", "1", "YOURKEY")

    # Read areas (?WA), zones (?WB), outputs (?WQ) and system status (?WS)
    snapshot = await panel.refresh()
    print(snapshot.areas, snapshot.zones)

    # Control
    await panel.arm_areas([1], bypass_faulted=False, force_arm=False, instant=False)
    await panel.disarm_areas([1])
    await panel.set_output(1, OutputState.PULSE)

    await panel.disconnect()


asyncio.run(main())
```

## Realtime Status (S3)

```python
import asyncio
from pydmp import DMPStatusServer


async def run():
    server = DMPStatusServer(host="127.0.0.1", port=5001)
    server.subscribe(print)  # each acknowledged event, as a ParsedEvent
    await server.start()
    await asyncio.sleep(3600)


asyncio.run(run())
```

## Upgrading to 2.0

Upgrading from 1.x? See [Upgrading to 2.0](guide/migration.md) for every breaking change, in the order most
likely to affect an integration, and the deprecations that still work through 2.x.
