# Panel Compatibility

PyDMP aims to support all DMP panels with TCP/IP capability. This page states what each panel and feature
rests on: firmware evidence, the vendor client, or a bench session with a real panel.

**Have a different panel?** Your testing helps expand support. Submit a [compatibility report](https://github.com/amattas/pydmp/issues/new?template=panel_compatibility.yml) to help other users.

## Status and Evidence Legend

Panel status:

- **Bench confirmed**: run against a real panel and recorded
- **Implemented against firmware evidence**: built and tested against the validated [wire protocol](protocol.md)
  and pydmp's protocol-accurate fake panel, not yet confirmed on a real panel by this release
- **Reported Working**: community reports indicate compatibility
- **Untested**: no testing data available
- **Not Compatible**: known incompatibilities

Evidence tags, as the [wire protocol reference](protocol.md#sources-and-confidence) defines them: **[F]**
firmware-proven (XR150 v213), **[F+L]** firmware and DMP Remote Link agree, **[L]** Remote Link only,
**[bench]** still needs a real panel (the number is the reference's open item).

## XR150

**Status**: Implemented against firmware evidence (XR150 v213); bench confirmation for pydmp 2.0 pending.

| Feature | pydmp API | Evidence |
|---------|-----------|----------|
| Login, logout | `connect()`, `disconnect()` | [F+L]; trailing NUL and pre-login `+V` on port 2011 [bench] (1); `-VB` on a double login [bench] (2) |
| Keep-alive | `start_keepalive()` | [F+L]; the unsolicited `+V` after 90 s idle [bench] (2) |
| Version and identity | `panel.identity` | [F+L] |
| System status, inventory | `get_system_status()`, `get_inventory()` | [F+L] (`?WS`), [F] (`?WX`) |
| Areas | `refresh()`, `get_areas()` | [F] |
| Zones | `refresh()`, `get_zones()` | [F+L] |
| Arm | `arm_areas()` | [F+L]; the instant flag and the `--` arm gate [bench] (3) |
| Disarm | `disarm_areas()` | [F] (status tokens) |
| Zone bypass and reset | `bypass_zone()`, `restore_zone()` | [F] (status tokens) |
| Outputs | `get_outputs()`, `set_output()` | [F]; paging past 11 outputs [bench] (4); `!QD01S` [bench] (6) |
| Alarm silence | `silence_alarm()` | [F+L]; `!Q000O` on a real panel [bench] (6) |
| Sensor reset | `sensor_reset()` | [F+L] |
| Door access | `door_access()` | [F+L]; `+J`/`-JA` on a real panel (`!J01`) [bench] (6) |
| Keypad message | `keypad_message()` | [F+L]; `+M` on a real panel (`!M01…`) [bench] (6) |
| Panel clock | `get_clock()`, `set_clock()` (hazardous) | [F] (`!D` encoding, `zz` shift, year 2000 + `YY`), [F+L] (`!D` always answered `+D`); the `!D` + `?EM` round trip [bench] (6) |
| User codes | `get_user_codes()`, `check_code()` | [F] rows, [F+L] obfuscation; the seed with short, lowercase or non-hex keys [bench] (5) |
| Profiles | `get_user_profiles()` | [F]; the area-mask bit order [bench] (5) |
| Zone, area and device programming | `get_zone_programming()`, `get_area_programming()`, `get_device_programming()` | [F+L] widths and offsets; field meanings [bench] (7); the area-mask bit order [bench] (5) |
| Output programming | `get_output_programming()` | [F+L] layout; the walk inferred (medium) from firmware; its termination and a `Dnn`/`Fnn` selector [bench] (7) |
| Output groups, key fobs, holidays, output options | `get_output_groups()`, `get_key_fobs()`, `get_holidays()`, `get_output_options()` | [F+L] layouts, [F] paging; field meanings, the `?ZG` page tail, the `?ZQ` mode-dependent block, the `?ZQ` length at levels 114–170 and the key-fob numbers [bench] (7); the key-fob area-mask bit order [bench] (5) |
| Realtime events (Serial 3) | `DMPStatusServer` | [F+L] (CRC-16/ARC), [L] (ACK/NAK reply) |
| Discovery (SDDP) | `discover()`, `SddpListener` | [F]; the advertised `Type`, re-send interval, unicast `SEARCH` and MAC case [bench] |

**Configuration Notes**:

- The panel needs a remote key, and Remote Disarm enabled (otherwise a disarm is answered `-OO`).
- The account may be sent space- or zero-padded; `    1` and `00001` are equivalent.
- For realtime events: PC Log reports with NET comm type, realtime status per zone and area open/close reports.

A bench session (B1) runs on `main` before the 2.0.0 release; its results are recorded here when it completes.

---

## Other Panels

### XR350 / XR550

**Status**: Untested (Awaiting Reports)

One firmware image serves the XR150, XR350 and XR550 [F], so the same commands apply; the panels differ in
capacity (see [Panel Requirements](#panel-requirements)). If you have one, please test and
[report compatibility](https://github.com/amattas/pydmp/issues/new?template=panel_compatibility.yml).

---

### XR2500

**Status**: Untested (Awaiting Reports)

No firmware evidence covers the XR2500. If you have one, please test and
[report compatibility](https://github.com/amattas/pydmp/issues/new?template=panel_compatibility.yml).

---

### XT30 / XT50

**Status**: Untested (Awaiting Reports)

XT-series limits are not established, and XT-class panels report outputs with `?WR` [L], which pydmp does not
send. If you have an XT30 or XT50, please test and
[report compatibility](https://github.com/amattas/pydmp/issues/new?template=panel_compatibility.yml).

---

## How to Report Compatibility

Have you tested PyDMP with a DMP panel not listed here? We would appreciate your feedback.

1. **Test the panel** with PyDMP using the [Getting started](guide/getting-started.md) guide
2. **Document your findings** - which features work, which do not
3. **Submit a compatibility report** using our [Panel Compatibility Report](https://github.com/amattas/pydmp/issues/new?template=panel_compatibility.yml) template

Please include:

- Panel model number
- Firmware version (`pydmp system identity` prints the firmware level the panel reports)
- Features tested and their status
- Any configuration notes or quirks

## Panel Requirements

- **Network**: the command protocol listens on TCP 2001, 2011 and 8011 [F]; pydmp uses 2011 by default.
- **Remote key**: set in the panel; pydmp logs in with `!V2`.
- **Remote Disarm**: enabled, or every disarm is refused with `-OO`.
- **Discovery**: SDDP works over Ethernet only (not Wi-Fi or cellular), on the same network segment
  (multicast TTL 32).

Capacity (firmware presets [F]):

| Panel | Areas | Devices |
|-------|------:|--------:|
| XR150 | 8 | 8 |
| XR350 | 16 | 16 |
| XR550 | 32 | 16 |

Users are numbered 0001–9999 and profiles 000–100 on every model.

## Firmware Considerations

Row layouts of the user-code and profile pages depend on the panel's firmware level, so older firmware
returns narrower rows. pydmp selects the layout from the level the panel reports at connect; a panel older
than every layout pydmp knows raises `DMPUnsupportedFirmwareError`, and a panel newer than v213 (the newest
the evidence covers) is read with the newest layouts and logs one warning per connection; the programming
pages have no newest-layout fallback and refuse levels 600 and up (the 6xx line) before sending.

## Network Topologies

Only the wired Ethernet path is planned for the bench session. For the others, behaviour is not established:

| Topology | Status |
|----------|--------|
| Panel to switch to computer (same LAN) | Not established (bench pending) |
| Panel to Wi-Fi bridge to router to computer | Not established (SDDP discovery does not run over Wi-Fi) |
| Panel to internet to VPN to remote computer | Not established |
| Panel (serial) to serial-to-Ethernet converter | Not established |

## Troubleshooting Compatibility Issues

If you are having issues with an unlisted panel:

1. **Verify network connectivity**: can you reach the panel's address?
2. **Check port access**: is port 2011 open and accessible?
3. **Test authentication**: do you have the correct remote key and account number?
4. **Enable debug logging**: run with `--debug` for frame-level output (the remote key and user codes are
   redacted)
5. **Review panel programming**: remote key, Remote Disarm and network options
6. **Report the issue**: use our [Bug Report](https://github.com/amattas/pydmp/issues/new?template=bug_report.yml) template

## Reference Documentation

- [Wire protocol reference](protocol.md)
- [DMP Official Website](https://www.dmp.com/)
- [PyDMP Documentation](https://amattas.github.io/pydmp/)

---

**Last Updated**: 2026-12-05

**Maintainer Note**: This document is community-driven. Panel compatibility is based on firmware evidence,
bench sessions and user reports. If you have updates or corrections, please submit a pull request or open an
issue.
