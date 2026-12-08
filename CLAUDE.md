# pydmp — agent instructions

## 1. What pydmp is

A standalone Python library for DMP (Digital Monitoring Products) XR-series alarm panels over TCP/IP.
Async-first (`DMPPanel`) with a sync facade (`DMPPanelSync`), zero runtime dependencies (the CLI is the
optional `pydmp[cli]` extra), Python >= 3.12, Apache-2.0, fully typed (`py.typed`, mypy strict). It is
not a Home Assistant integration and not tied to any home-automation platform; hass-dmp is its main
consumer.

## 2. Sources of truth

- **Wire protocol: `docs/protocol.md`.** Every request, reply token, range and hazard in code, tests,
  fixtures and docs must match it. Facts it tags **[bench]**, or lists under "Open items needing a real
  panel", are unproven until a bench session closes them; keep the tag wherever the fact is repeated.
- Maintainer decisions are recorded in the maintainer's local, uncommitted `DECISIONS.md`; it is not part
  of the repository. Treat recorded decisions as final.
- Research material lives under the gitignored `panel/` directory. For protocol questions about it, use
  Binary Ninja (headless) analysis, not only strings or reconstructed source.

## 3. Quick start

```python
from pydmp import AreaState, DMPPanel

panel = DMPPanel(port=2011)
await panel.connect(host, "1", "ABCD1234")
snapshot = await panel.refresh()
areas = await panel.get_areas()
await panel.arm_areas([1], instant=False)
await panel.disarm_areas([1])
if areas[0].state is AreaState.ARMED:
    ...
await panel.disconnect()
```

Sync scripts: `DMPPanelSync()` with `connect(host, account, remote_key)`, `get_areas()`, `disconnect()`.

## 4. Modules (`src/pydmp`)

| Module | Responsibility |
|---|---|
| `__init__.py` | Public facade: `__all__`, `__version__` |
| `_log.py` | `PACKAGE_LOGGER` (`pydmp`) with one `NullHandler`; `sensitive_scope()`/`in_sensitive_scope()` (contextvar) |
| `safety.py` | Tiers (D3/D3a): `@hazardous(spec)` gate on `allow_hazardous`, `@sensitive` log scope, `refuse_unless_allowed` (also called by `Session.request`), `iter_tiered`/`TieredMember`, `tier_of`, `is_sensitive` |
| `_config.py` | Front-end config shared by `pydmp` and `pydmp-mqtt` (no click, no MQTT client): `PanelSettings`, `ConfigError`, `load_settings`, `EXIT_CODES`/`exit_code_for` |
| `_compat.py` | `deprecated(replacement)` (the one deprecation mechanism, functions, coroutines and classes) and `iter_deprecated()` |
| `wire/` | Pure wire format: `spec` (`CommandSpec`, `Request`, `Tier`, `CursorGroup`), `registry` (the allow-list: every `CommandSpec` pydmp may send, `ALL_SPECS`, `require_registered`; the read-only programming-page specs are defined in `_programming_specs`), `fields` (exact-width validators), `codes` (`AckCode`, `NakCode`, `AuthFailure`), `replies` (closed `Reply` union, `decode_reply`), `framing` (`encode_request`, `strip_account`, `FrameReader`: CR end, optional NUL, STX resync, bounded), `redact` (`redact()`, the only log-redaction code), `layouts` (firmware-level `RowLayout`/`LayoutTable`, `decode_fixed_row`, `NumberedPage`/`decode_numbered_page`), `pages/scans` (`*WB`, `*WA`, `*WQ`), `pages/system` (`? `, `?ZX1`, `?WS`, `?WX`, the `+EM` window header), `pages/history` (`+EI` pages split by each row's `LLL`: `split_history_rows`, `decode_history_page`), `pages/users` and `pages/profiles` (`?P=`/`?U` rows by firmware level), `encoders/users` and `encoders/profiles` (`!P=`/`!U` rows over the same layouts: `encode_user_row`, `validate_user_write`; `encode_profile_row`, `encode_areas_mask`; shared placement in `encoders/_rows`; `EncodedRow`/`Row` in `rows`), `pages/programming` (`?ZL`/`?Zl`, `?Za`, `?Zi`, `?ZF`, `?ZG` (`groups`), `?ZK` (`fobs`), `?ZH` (`holidays`), `?ZQ` (`output_options`) layout tables and page decoders; `fixed_layout` and `template_fields` in `layouts`) |
| `session/` | `transport` (`Transport`: one request on the wire under the wire lock, read to one frame, fail-closed; `Pacer`/`IntervalPacer`, `ConnectionFactory`, `log_frame`, `DEFAULT_PORT`), `session` (`Session`: login/logout, wire lock, tier gate, `request`), private `_pump` (`Pump`: single reader, pending slot, counted late keep-alive replies, `SessionState`), `_cursor` (`CursorLocks`: `?WA`/`?WB`/`?WX` cursor groups), `_expect` (`ExpectReplies`: `expect_ack`/`expect_data`), `_outcome` (`check_reply`, `error_for`), `keepalive` (`KeepAlive`: `!H` with `*H` checked, 3-miss rule; `Clock`, `MonotonicClock`), `paging` (`iter_cursor_pages`, `ResendWalk`/`iter_resend_last`, `iter_numbered_rows`), `supervisor` (`PanelSupervisor`: reconnect with backoff, re-login after `+V`, shielded reconnect attempt), `_supervision` (`Availability`, `PanelCredentials`, `Backoff`, `SupervisedPanel`, `AvailabilityReporter`, re-exported by `supervisor`) |
| `panel/` | `DMPPanel` = `_PanelCore` (`core`: connect/disconnect, identity, keep-alive, connection guard) + mixins `status` (`refresh`, getters, registry), `control` (arm/disarm, bypass/restore, outputs, alarm silence, sensor reset), `system` (`?WS`, `?WX`), `users` (`UsersMixin`: `get_user_codes`, `get_user_profiles`, `check_code`), `actions` (`door_access`, `keypad_message`, `get_clock`; `read_clock` under the history cursor), `hazardous` (`HazardousMixin(UsersMixin)`, all `@hazardous`: `set_clock`, `write_user`/`delete_user` (`@sensitive`, under `_write_lock`), `write_profile`, `forgive_user`), `history` (`HistoryMixin.get_event_history`: `?EM` window and `?EI` pages under one history-cursor hold), `programming` (`ProgrammingMixin`: `get_zone_programming`, `get_area_programming`, `get_output_programming`, `get_device_programming`, `get_output_groups`, `get_key_fobs`, `get_holidays`, `get_output_options`; sets `Zone.zone_type`) with `_walks` (the two-range `?Zl` zone-slot and `?ZF` device walks), `events` (`attach_status_server`, `apply_event`) |
| `entities/` | `Area`, `Zone`, `Output` handles (`area`, `zone`, `output`), the `CommandSender` protocol (`sender`) and `EntityRegistry` (`registry`: one live `Area`/`Zone` per number and `Output` per selector, copy-on-write read-only mappings) |
| `model/` | Frozen values: `state` (`AreaState`, `ZoneState`, `OutputState`, `SystemItemState`), `snapshot` (`PanelSnapshot`, `AreaInfo`, `ZoneInfo`, `OutputInfo`, `PanelIdentity`, `SystemStatus`, `Inventory`, `FirmwareLevel`, `PanelClock`), `results` (`ArmResult`, `FaultedZone`), `users` (`UserCode` with code/PIN out of `repr`, `redacted()`, `to_dict(include_secrets=)`; `UserProfile`), `programming` (`ZoneType`, `BadZones`, `DualAuthority`, `ZoneProgramming`, `AreaProgramming` with the account out of `to_dict()` by default, `OutputProgramming`, `DeviceProgramming`, `OutputGroup`, `KeyFob`/`KeyFobButton`/`FobButton`, `Holiday`, `ProgrammingScan`), `output_options` (`OutputOptions`, `OutputAssignments`), `history` (`HistoryBuffer`, `HistoryWindow`), `types` (`Unsubscribe`) |
| `crypto.py` | `?P=` row obfuscation, pure: `key_term`, `key_term_proven`, `row_seed`, `keystream`, `xor_secret_block` |
| `sync/` | `DMPPanelSync` and `discover_sync` (`panel`), `DMPTransportSync` (`session`), `DMPStatusServerSync` (`events`) over a private `LoopThread` (`_runner`, `_adapter`); deprecated `AreaSync`/`ZoneSync`/`OutputSync` shims (`_legacy`, removed in 3.0) |
| `exceptions.py` | `DMPError` hierarchy: `DMPConnectionError` (→ `DMPAuthenticationError`, `DMPSessionExpiredError`, `DMPTimeoutError`), `DMPCommandError` (→ `DMPCommandRejectedError`, `DMPCommandNAKError` → `DMPAreaError` (→ `DMPArmRefusedError`), `DMPZoneError`, `DMPOutputError`), `DMPProtocolError` (→ `DMPInvalidResponseError`, `DMPUnsupportedFirmwareError`), `DMPInvalidParameterError`, `DMPHazardousDisabledError`, `DMPDiscoveryError` |
| `events/` | Serial 3 (PC Log): `frame` (`parse_frame`, `parse_history_row`, CRC-16/ARC, ACK/NAK bytes, `message_from_body`), `model` (`S3Message`, `ParsedEvent`, `EventHistory`, `account_matches`), `parser` (`parse_s3_message`), `server` (`DMPStatusServer`: ACK/NAK before a bounded dispatch, `subscribe`), `apply` (`apply_event`); `sync/events.py` is `DMPStatusServerSync`, `testing/s3.py` the frame oracle and `S3Client` |
| `discovery/` | SDDP panel discovery: `sddp` (pure: `parse_sddp`, `panel_from_message`, `build_search`, `DiscoveredPanel`, `PanelTable`, `ChangeKind`/`DiscoveryChange`, bounds), `_udp` (shared socket setup and the strict IPv4 check; `SDDP_GROUP`, `SDDP_PORT` and `ALL_INTERFACES` live in `const/sddp.py`), `scanner` (active: `discover()`), `listener` (passive: `SddpListener`); `sync/panel.py` has `discover_sync`, `testing/sddp.py` the `FakeSddpPanel` oracle |
| `cli/` | `pydmp` command-line tool (`pydmp[cli]`): group and entry point, `__main__` (`python -m pydmp.cli`), `_runner` (`@panel_command`), `_render`, verb groups `status`, `control`, `actions` (`door-access`, `keypad-message`, `get-clock`, `set-clock`), `users`, `events` (`listen`, `event-history`), `system`, `program` (`zones`, `areas`, `outputs`, `devices`), `discover` (no config, no session), `mqtt` (lazy call of `pydmp.mqtt.__main__.main`) |
| `mqtt/` | MQTT bridge (`pydmp[mqtt]`, `pydmp-mqtt`; the only aiomqtt/paho importer is `client`): `__init__` (install-hint guard), `config` (`load_bridge_config`, `MqttConfig`: the `mqtt:` section, env/file credential refs, `CommandsConfig`), `_validate` (scalar config checks shared by `config`/`ha_config`), `ha_config` (`HaDiscoveryConfig`, `AlarmPanelConfig`, `parse_ha_discovery`), `client` (`BrokerClient` Protocol incl. `subscribe`/`messages`, `InboundMessage`, `AiomqttClient`, `BrokerSettings`, `Will`, `BrokerConnectionError`), `topics` (`Topics` incl. the command, result and HA topics, `validate_topic_prefix`, `HA_PREFIX`), `payloads` (`encode_json` and the sorted compact JSON encoders incl. `encode_result`, `ONLINE`/`OFFLINE`, `AreaView`/`ZoneView`), `commands` (pure: `CommandName`, `parse_command`, `BINDINGS`, `NOT_EXPOSED`), `_payload` (pure payload shape: `MAX_PAYLOAD`, `CommandPayloadError`, JSON decode, `id` and key type checks), `dispatch` (`CommandDispatcher`: retained/unknown drop, bounded queue, single worker, per-command hazardous gate, `ResultError`), `state` (`StatePublisher`: retained cache, publish on change, availability last), `connection` (`broker_settings` with the last will, `stay_connected`: broker backoff and reconnect, each connection served by the bridge), `inbox` (`EventInbox`: own-account Serial 3 events, bounded, starts the listener; `RefreshOverlay`: the last event per entity applied during each refresh), `ha_discovery` (pure: HA device payload builders, `alarm_panel_state`, `alarm_command`, `bypass_command`), `ha_publisher` (`HaDiscoveryPublisher`: discovery publish/removal, birth republish with jitter, HA commands into the dispatcher), `bridge` (`MqttBridge`: `PanelSupervisor` + poll + Serial 3 events + command subscription, `purge_ha_discovery`), `__main__` (`main`: signals, exit codes, `--purge-ha-discovery`) |
| `const/` | `events`, `strings` (`AREA_STATUS`/`ZONE_STATUS`/`OUTPUT_STATUS` keyed by `AreaState`/`ZoneState`/`OutputState`), `sddp` (`SDDP_GROUP`, `SDDP_PORT`, `ALL_INTERFACES`) constants |
| `testing/` | Public fake panel (`pydmp.testing`): `FakePanel` (`server`, thread-hosted loopback), `Scenario`/`FakeArea`/`FakeZone`/`FakeOutput` (`scenario`, value checks in `_checks`), private session rules (`_rules`) and `?WB`/`?WA`/`?WQ`/`?P=` and programming-page pagers and `? `/`?ZX1`/`?WX` replies (`_pages`), the `?U` pager, `populated` and the `!U` row reader `read_profile_row` (`_profiles`), `?EM` windows and `?EI` pages over verbatim rows (`_history`), `!P=`/`!U`/`!E009` writes read with the fake's own oracle (`writes`), `FakePanel.delay()`, own `frames`, `crc` and `?P=` obfuscation oracle with hand-derived `KAT_ROWS` and `read_user_row` (`obfuscation`), `FakeSddpPanel` (`sddp`, loopback UDP); imports no pydmp framing |

A PR that adds, moves or deletes a module updates this table.

## 5. Protocol essentials (from `docs/protocol.md`)

- Request: `@AAAAA<class><root>[args]CR`. `AAAAA` is exactly 5 chars, right-justified; a space reads as
  `0`, so `    1` equals `00001`. Class `!` command, `?` query, `=` programming write. ("Framing")
- Reply: `STX @ SP AAAAA <body> CR [NUL]`. Body is `*…` data, a `+…`/`-…` status token, `*H`, or `--`
  (generic reject). The trailing NUL is optional **[bench]** (open item 1). ("Framing")
- Send one request at a time and wait for its reply; two requests in one TCP read can parse as one frame.
  ("Framing")
- Idle timeout 90 s, reloaded by login, `!H` and any command not answered `--`; on expiry the panel sends
  an unsolicited `+V` **[bench]** (open item 2). Whether port 2011 requires login (pre-login `+V`) is panel
  configuration **[bench]** (open item 1). ("Session")
- `?WA`, `?WB` and `?WX` share per-session cursor state: never run `?WA` or `?WX` in the middle of a `?WB`
  scan. ("Session")

## 6. Commands

Rule: any fact `docs/protocol.md` tags **[bench]** or lists under "Open items needing a real panel" keeps
that tag here, with its open-item number.

| Wire | Reply | `docs/protocol.md` section |
|---|---|---|
| `!V2<KEY8>` (key right-padded with spaces to 8) | `+V0…`/`+V1…` success; `-VC` wrong key, `-VA` login not allowed, `-VB` busy or already logged in (double login **[bench]**, open item 2), `-VU` account mismatch | Login `!V2` |
| `!V0` | `+V` (session reset) | Logout `!V0` |
| `!H` | `*H` | Keep-alive `!H` |
| `? ` | `* ` + version, model, date | Version `? ` |
| `?ZX1` | `*ZX1` + 12 hex MAC + 8 hex serial | Identity `?ZX1` |
| `?WS` | `*WS` + 14 chars | System status `?WS` |
| `?WX` | `*WX1` + object counts (slow) | Inventory `?WX` |
| `?WA<aa>` from `01` | `*WA` + up to 10 rows + `--`; loop `?WA<last+1>` until exactly `*WA--` | Areas `?WA<aa>` |
| `?WB**Y001`, then bare `?WB` | `*WB` + 0..11 records + `-`; the only end signal is `*WB-` | Zones `?WB` |
| `?WQ<sss>` from `001` | `*WQ` + 0..11 rows + `---`; re-send `?WQ<last selector>` and drop the duplicate first row **[bench]** (open item 4) | Outputs `?WQ<sss>` |
| `!C<AA>[<AA>…],<B><F><I>` (bypass, force, instant) | `+C`, `+CB`, `+CF`, `-CA`, `-CS` + rows, `--`; instant flag and the `--` gate **[bench]** (open item 3) | Arm `!C` |
| `!O<AA>[<AA>…][,]` | `+O`, `-OA`, `-OO` | Disarm `!O` |
| `!X<ZZZ>` / `!Y<ZZZ>` | `+X`, `-XU`, `-XP` / `+Y`, `-YU` | Zone bypass / reset `!X` `!Y` |
| `!Q<SSS><M>` (`SSS` = 3-digit output, `Dnn` door or `Fnn` favorite with `Fnn` limited to `F01`–`F20`; `M` in `O S P M T`) | `+Q`, `-Q`; the panel never rejects on `M`, so the client validates it | Outputs `!Q` |
| `!Q000O` (alarm silence) | `+Q` **[bench]** (open item 6) | Outputs `!Q` |
| `!E001` (sensor reset) | `+E` | Sensor reset `!E001` |
| `!J<NN>` (never `!J00`) | `+J`, `-JA` **[bench]** (open item 6) | Door access `!J<NN>` |
| `!M<NN><LL><text>` | `+M` **[bench]** (open item 6) | Keypad message `!M<NN><LL><text>` |
| `!D…` (hazardous; validate every field) | always `+D` **[bench]** (open item 6) | Set time `!D` |
| `?EM…` / `?EI<NNNNN>` | `+EM…` / `+EI…`; full paging and row-split arithmetic **[bench]** (open item 6) | Get time / event history `?EM` `?EI` |
| `?P=<NNNN>` | `*P=` + 0..2 rows + `----`; LFSR obfuscation seeded by the user **number** (seed with short, lowercase or non-hex keys **[bench]**, open item 5) | `?P=<NNNN>` user codes |
| `?U<NNN>` (000–100 only) | `*U` + 0..2 rows + `----` | `?U<NNN>` profiles |
| `!P=<rows>----` / `!U<rows>---` (hazardous; ≤ 6 rows, each name ends in `0x1E`; the client checks codes) | `+P` / `+U`; round trip and deleted-user listing **[bench]** (open item 9) | Writes (hazardous) |
| `!E009<p><uuuu>` (hazardous; sent as `!E0091<uuuu>`, never user `0000`) | `+E`, `-E`; effect **[bench]** (open item 10) | Do not send `!E009` |
| `?ZL<NNN>` / `?Zl<NNN>` (zones 001–999) | `*ZL` one zone (unprogrammed reads type `UN`) / `*Zl` + 0..2 rows + `---`; loop from the next number with a zone slot (`011` after `010`, `(k+1)1` after `k4`, `500` after an empty page below 500), a number with no slot returns no row; fixed width by firmware level (98 on v213); field meanings **[bench]** (open item 7) | Programming pages `?ZL<NNN>` |
| `?Za<NN>` (areas 01–32) | `*Za` + 0..6 rows + `--`; loop `?Za<last+1>`; no layout below level 100; field meanings **[bench]** (open item 7) | Programming pages `?Za<NN>` |
| `?Zi<NNN>` (3-digit output only) | `*Zi` rows cut at a 150-byte budget + `-` fill; re-send `?Zi<last>` and drop the repeat, inferred (medium); walk termination and `Dnn`/`Fnn` selector **[bench]** (open item 7) | Programming pages `?Zi<NNN>` |
| `?ZF<NN>` (devices 01–96) | `*ZF` + 0..4 rows + `--`; loop `?ZF<last+1>` over the dense devices 1..device count, then from `?ZF17` for 17-96 (the short reply past the dense range: `*ZF--` or `--` **[bench]**, open item 7); field meanings **[bench]** (open item 7) | Programming pages `?ZF<NN>` |
| `?ZG<NNN>` (groups 001–020) | `*ZG` rows cut at a 150-byte budget + a 4-byte tail (`---` + `-` or an output character); loop `?ZG<last+1>` until no row or last ≥ 20; the exact tail and field meanings **[bench]** (open item 7) | Programming pages `?ZG<NNN>` |
| `?ZK<NNN>` | `*ZK` + 0..2 78-char records (no name, no `0x1E`) + `---`; loop `?ZK<last+1>`; fob numbers are zone numbers (L: 400–449) **[bench]** (open item 7); field meanings **[bench]** (open item 7), area-mask bit order **[bench]** (open item 5) | Programming pages `?ZK<NNN>` |
| `?ZH1` / `?ZH2` | `*ZH1`/`*ZH2` (the request's half echoed) + 20 cells of class + day + month, `A0000` empty, no fill; no layout below level 100; **[bench]** (open item 7) | Programming pages `?ZH1`/`?ZH2` |
| `?ZQ` | `*ZQ` + one fixed record, 59/74/77/80/83 by level, no fill; the length at levels 114–170 **[bench]** (open item 7); the mode-dependent block **[bench]** (open item 7) | Programming pages `?ZQ` |

**Three tiers** (maintainer decisions D3, D3a):
1. Normal API: everything in the table above except `!D`, `!P=`, `!U` and `!E009`.
2. Opt-in hazardous: user and profile writes (`!P=`, `!U`), lockdown, forgive user, set time (`!D`). From
   2.0 these are gated by a `@hazardous` decorator; results carrying secrets are marked `@sensitive` and
   redacted in logs. Lockdown (`!E014`) is withheld until a bench capture exists (open item 10).
3. Never implemented: initialize (`!E004`–`!E007`), firmware and Z-Wave transfer, every `=` programming
   write.

**Do not send** ("Do not send"): any `=` command; `!E004` `!E005` `!E006` `!E007` (initialize); `!E014`
lockdown, `!E010`, `!E011`, `!E015`–`!E023`, `!E008`; any `!E` selector not on an allow-list (it is
truncated to 8 bits: `!E257` runs `!E001`, `!E260` runs `!E004`); `!J00`; `!RU`, `!RZ…`, `!RL…`,
`!G0`–`!G3`, `!T0`; `!I`, `!Na`/`!Ne`/`!No`, `!S…`, `!Z…`, `!K`. Hazardous tier only: `!D` with every
field validated client-side; `!P=` and `!U` only through `WRITE_USER`/`WRITE_PROFILE` with an
encoder-made row (user 0001–9999, profile 001–100; `!U000` is open item 9 **[bench]**);
`!E009<p><uuuu>` forgive user only through `FORGIVE_USER` (user never `0000`).

**Never log**: the remote key, user codes and PINs, `?ZZ`, `?ZI1`/`?ZI2`/`?Zn`/`?Zn2` payloads.

## 7. Development

- Environment: conda env `pydmp-py312` (Python 3.12, the floor) with `pip install -e '.[dev]'`
  (`hypothesis` included, so `tests/test_fuzz.py` runs). Run tools from the repo root.
- Gates, all clean before a commit is called done:
  ```bash
  ruff check . && ruff format --check .
  python -m mypy                      # strict: src, tests, scripts
  bandit -q -r src
  python -m pytest -q                 # branch coverage >= fail_under in pyproject.toml
  python -m build && twine check --strict dist/*     # when packaging changes
  zensical build --clean --strict     # zero warnings, when docs/ or zensical.toml changes
  ```
- TDD: a failing test first for every feature and fix, and its red run recorded. No test bloat: input
  variations are rows of one parametrised test; extend an existing test before adding a sibling; no
  mock-wiring assertions; no test that can only fail when another fails. Deleting or merging tests needs
  a maintainer-approved candidate list and its own commit.
- Quality bar: PEP 8; Google-style docstrings with `Raises:` on public items; no `Any` in public
  signatures; modules <= 400 lines, functions <= 50 lines, complexity <= 10.
- Structural gates (`LEGACY_MODULES` and the `tests/` ruff baseline may only shrink; the tests assert exact
  equality):
  - `tests/test_code_size.py`: no exemptions; any module > 400 or function > 50 lines fails.
    `test_src_ruff_baseline_is_empty` rejects a `ruff.toml` per-file-ignore that reaches `src/` (path,
    glob, basename, `!` negation, `{a,b}` braces, `extend-per-file-ignores`, under `[lint]` or the
    deprecated top level) outside `POLICY_SRC_IGNORES`, an `exclude`/`extend-exclude` entry matching `src/`,
    `extend = …`, a root `.ruff.toml` and any ruff config file under `src/`; a policy ignore adds its entry
    (with reason) in the same commit as its `ruff.toml` line. Keys and exclude entries are resolved against the
    repo root first, as ruff does (trailing `/`, `.`/`..` segments, including `../<root name>/src`,
    absolute paths under the repo root); one that names the root or resolves outside it (`../**`,
    `../*/src/**`, an absolute parent, `/**`) is treated as reaching `src/`. The guard does not inspect the
    global `ignore`/`extend-ignore` lists, the mccabe/pylint limits (`max-complexity`, `max-args`, …) or a
    file-level `# ruff: noqa` comment in `src/`; review those by hand.
  - `tests/test_layers.py`: import layering (`data` → `pure` → `session` → `orchestration` → `sync`;
    `front` and `testing` see public names only); not-yet-layered modules sit in `LEGACY_MODULES`.
  - `tests/test_public_api.py`: hass-dmp's and the 1.x sync script's import paths and call shapes. A row
    changes only together with a `docs/guide/migration.md` entry.
- Ruff baseline: `ruff.toml` grandfathers existing violations per file (`# baseline: PR <n>`), for `tests/`
  only; the `src/` baseline is empty. New files get no entry; the PR that rewrites or deletes a file deletes
  its entry.
- Pytest runs with `--strict-markers`; the `bench` marker is registered for tests that need the bench
  panel. `panel_target` points a `bench` test at the XR150 only under `pytest --bench -m bench` with
  `PYDMP_BENCH_HOST`/`_ACCOUNT`/`_KEY` set (key via `op run`); otherwise at `pydmp.testing.FakePanel`.
- Git: Conventional Commits, no attribution trailers; never rebase, amend or force-push pushed commits.

## 8. Documentation (Zensical + mike)

Docs are built with [Zensical](https://zensical.org) (config: `zensical.toml`, content: `docs/`) and versioned with the [Zensical fork of mike](https://github.com/squidfunk/mike) at `https://amattas.github.io/pydmp/`. The mike fork is not on PyPI — `requirements-docs.txt` pins it by commit.

`scripts/publish_versioned_docs.py` (selection logic in `scripts/docs_versioning.py`, tests in `tests/docs/`) rebuilds the whole `gh-pages` branch on every run from `main` plus the git tags, then force-pushes it. `docs.yml` is a thin caller of the shared `mattas-net/.github` docs workflow, which always checks out `main` (full history + tags), whatever ref triggered it.

### Version Mapping (handled by `scripts/publish_versioned_docs.py`)

| Version | Built from | Alias |
|---------|------------|-------|
| `dev` | `main` | none |
| `X.Y` (one per minor line) | newest stable `X.Y.Z` tag of that line (pre-release tags are never published) | the source tag itself (e.g. `1.1.0`, so old full-version URLs keep resolving), plus `latest` on the highest stable line — the site default (`dev` is the default until a release exists) |

| Trigger | Effect |
|---------|--------|
| Push to `main` (`docs.yml`) | republish all versions |
| Release run from an `X.Y.Z` tag (after the GitHub release; calls `docs.yml`) | republish all versions, now including the new tag |
| Manual Docs run | republish all versions |

The API reference (`docs/api/reference.md`, gitignored) is generated with pydoc-markdown for `main` and for each published tag at build time. mike commits every version to the `gh-pages` branch, which GitHub Pages serves directly (Pages source = `gh-pages` branch). Pages serves `gh-pages` only for public repos; private repos build `gh-pages` but keep Pages disabled.

### Local Testing
```bash
pip install -e ".[docs]" -r requirements-docs.txt
pydoc-markdown -I src -p pydmp > docs/api/reference.md  # generated, gitignored
zensical serve  # http://127.0.0.1:8000/
python scripts/publish_versioned_docs.py --list  # versions a publish would build
```

### Troubleshooting
- Docs not updating: check [GitHub Actions](https://github.com/amattas/pydmp/actions) and that the `gh-pages` branch exists
- Version selector missing: ensure `zensical.toml` has `[project.extra.version]` with `provider = "mike"` and `default = "latest"`
- Wrong versions or default: run `python scripts/publish_versioned_docs.py --list` and check the tags; a manual Docs run rebuilds everything
