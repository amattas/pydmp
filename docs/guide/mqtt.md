# MQTT bridge

`pydmp-mqtt` publishes one panel to an existing MQTT broker: retained state topics, a Serial 3 event stream,
optional command topics and optional Home Assistant MQTT discovery. It is a client of your broker; it does not
run one.

```bash
pip install "pydmp[mqtt]"
pydmp-mqtt --config config.yaml      # or: pydmp mqtt, or python -m pydmp.mqtt
```

It runs until SIGTERM or `Ctrl+C`: it then publishes `offline`, logs out of the panel and disconnects. A config
error exits 1; a refused remote key exits 4 without retrying (the key is never locked out by retries). Every
other outage, panel or broker, is retried with backoff (10 s doubling to 300 s).

## Configuration

The bridge reads the `panel:` section every pydmp tool reads, plus an `mqtt:` section. Every key under `mqtt:`
is checked: an unknown key is an error. Secrets are never literals: the panel's `remote_key` may be a literal or
a reference, the broker password must be `{env: NAME}` or `{file: PATH}`.

```yaml
panel:
  host: 192.168.1.50
  account: "1"
  remote_key: {env: PYDMP_REMOTE_KEY}

mqtt:
  broker:
    host: mqtt.example.lan
    port: 1883                       # default 1883, or 8883 with tls
    username: pydmp                  # optional
    password: {file: /run/secrets/mqtt_password}
  tls:                               # optional; the broker's hostname is always checked
    ca_file: /etc/ssl/certs/mqtt-ca.pem
    cert_file: /etc/pydmp/client.pem # optional client certificate
    key_file: /etc/pydmp/client.key  # unencrypted key
  client_id: pydmp-00001             # default pydmp-<account>; at most 23 characters
  base_topic: pydmp/00001            # default pydmp/<account>
  qos: 1                             # 0, 1 or 2, for every publish and subscription
  retain: true                       # state, availability and HA discovery are retained
  poll:
    refresh: 30                      # seconds between full refreshes (at least 10)
  listener:                          # Serial 3 realtime events; omit to poll only
    host: 127.0.0.1
    port: 5001
  commands:
    enabled: false                   # command topics; off by default
    hazardous: []                    # hazardous commands allowed by name, e.g. [set_clock]
    queue_size: 16                   # commands waiting while one runs (1-256)
  ha_discovery:
    enabled: false                   # Home Assistant MQTT discovery; off by default
    prefix: homeassistant            # HA's discovery prefix; its birth topic is <prefix>/status
    jitter: 5                        # most seconds of random delay before a republish on HA's birth (0-60)
    device_name: null                # default "DMP <model>"
    zone_device_classes: {}          # {zone number: HA binary_sensor device class}, e.g. {1: door, 3: motion}
    alarm_panels: []                 # see "Alarm panels" below; needs commands.enabled
```

`base_topic` and `ha_discovery.prefix` must not contain `+`, `#` or NUL, start with `$`, or start or end with
`/`. `config.yaml.example` in the repository carries the same section, commented.

## Topic map

`<base>` is `mqtt.base_topic`, by default `pydmp/<account>` with the account as five digits (`pydmp/00001`);
there is no extra account level. Every JSON payload has sorted keys and no spaces, so an unchanged state gives
the same bytes and is not published again.

| Topic | Retained | Payload |
|---|---|---|
| `<base>/availability` | yes | `online` / `offline`; also the bridge's last will (`offline`) |
| `<base>/identity` | yes | `{"build_date", "firmware_level", "mac", "model", "serial"}` |
| `<base>/system` | yes | each `?WS` item `normal`, `trouble` or `null` (not used): `ac_power`, `battery`, `printer`, `tamper`, `telephone_line_1`, `telephone_line_2`, `wireless` |
| `<base>/area/<n>` | yes | `{"alarm", "late", "name", "number", "schedule", "state"}`, `state` `armed` or `disarmed` |
| `<base>/zone/<n>` | yes | `{"bypassed", "name", "number", "state"}`, `state` one of `normal`, `open`, `short`, `bypassed`, `low_battery`, `missing`, `unused` |
| `<base>/output/<sss>` | yes | `{"name", "selector", "state"}`, `state` one of `off`, `steady`, `pulse`, `temporal`, `wink`, `panic_alarm`, `panic_test`; doors as `D01` |
| `<base>/event` | no | every Serial 3 event of the panel's account: `{"area", "area_name", "category", "is_replay", "minutes_ago", "qualifiers", "system_code", "type_code", "user", "zone"}` |
| `<base>/command/<name>` | never | commands to the bridge (below), when `commands.enabled` |
| `<base>/command/<name>/result` | no | one JSON result per command |
| `<base>/ha/alarm/<id>/state` | yes | an HA alarm panel's derived state (below) |
| `<base>/ha/alarm/<id>/set` | never | HA alarm-panel commands (`ARM_HOME`, ..., `DISARM`) |
| `<base>/ha/zone/<n>/bypass/set` | never | an HA bypass switch's `ON` / `OFF` |
| `<prefix>/device/pydmp_<mac>/config` | yes | the HA discovery payload of the whole device |
| `<prefix>/status` | (HA's) | read only: HA's birth message `online` |

State topics are published before `online`, after every connect, so a subscriber never sees `online` over stale
state. A zone whose `?WB` letter is `X` reads `bypassed`: the panel hides the electrical state of a bypassed zone,
so it is never reported closed. An event with `minutes_ago` above 0 is a replay: it is published but never
changes state.

## Commands

Command topics are off until `mqtt.commands.enabled: true`; the bridge then subscribes `<base>/command/+`. A
command payload is a JSON object of at most 1024 bytes with the command's keys and exact types (`true` is not a
number), plus an optional `id` (1-64 of `A-Z a-z 0-9 . _ : -`) echoed in the result. An empty payload is `{}`.
A topic level that is no command is ignored without a result.

Never publish a command with the retain flag. A command the broker replays from its retained store, when the
bridge subscribes or reconnects, is ignored (it would run again on every reconnect). A retained publish that
arrives while the bridge is subscribed is delivered live with the retain flag cleared (MQTT 3.1.1, and MQTT 5
without retain-as-published), so it runs once. Clearing it afterwards with an empty retained publish is
delivered live too and runs as `{}`: a command with required keys publishes an `invalid_payload` result, and
`sensor_reset` or `silence_alarm` runs again.

| `<name>` | Payload | Panel request (docs/protocol.md) |
|---|---|---|
| `arm` | `{"areas": [1, 2], "bypass": false, "force": false, "instant": false}` | `!C0102,NNN` ("Arm `!C`") |
| `disarm` | `{"areas": [1, 2]}` | `!O0102` ("Disarm `!O`") |
| `zone_bypass` / `zone_restore` | `{"zone": 12}` | `!X012` / `!Y012` |
| `output_set` | `{"output": "001", "mode": "steady"}`, `mode` one of `off`, `steady`, `pulse`, `momentary`, `temporal` | `!Q001S` ("Outputs `!Q`") |
| `sensor_reset` | `{}` | `!E001` |
| `silence_alarm` | `{}` | `!Q000O` |
| `door_access` | `{"door": 3}` | `!J03` |
| `set_clock` (hazardous) | `{"time": "2026-12-06T14:30:00"}` | `?EM`, then `!D…` |

Commands run one at a time, in arrival order. The result on `<base>/command/<name>/result` is
`{"command", "id", "ok"}` plus, on failure, `error`:

| `error` | Meaning |
|---|---|
| `invalid_payload` | The payload has the wrong shape (then `field` names the key, or `payload`), or the panel method refused a value's range before sending (no `field`) |
| `hazardous_disabled` | A hazardous command not named in `commands.hazardous` |
| `nak` | The panel refused: `code` (e.g. `-OO`) and `text`; `-CS` adds `faulted_zones` |
| `rejected` | The panel answered `--` |
| `unavailable` | No panel session (or it was lost while the command ran) |
| `busy` | `queue_size` commands are already waiting |

A successful `arm` adds `ack`: `+C`, `+CB` (zones bypassed) or `+CF` (zones forced).

## Safety

- No code is needed or sent: the bridge logs in with the remote key, and commands carry none. A payload byte is
  never logged and never echoed in a result.
- Anyone who can publish to `<base>/command/#` or `<base>/ha/#` can arm and disarm the panel. Use broker
  credentials and TLS, and a broker ACL that lets only trusted clients publish there. The bridge warns at start
  when commands are on without TLS, and when a broker password is configured without TLS.
- Hazardous commands (see [Safety tiers](safety.md)) run only when named in `commands.hazardous`, and Home
  Assistant discovery never advertises one.
- Home Assistant controls (switches, buttons, alarm panels) exist only with `mqtt.commands.enabled`; otherwise
  every HA entity is read-only.
- Serial 3 events update area, zone and alarm-panel state between polls (with HA discovery on, an alarm event
  starts a poll at once), and the Serial 3 port has no authentication: anyone who reaches it can forge that
  state until the next poll. Do not drive unlock or
  disable automations from these states unless the port is firewalled to the panel (for Docker, in the
  `DOCKER-USER` chain; see [Docker Compose](#docker-compose)).
- Disarm needs the panel's Remote Disarm option; without it the panel answers `-OO`, published as a `nak`
  result ("Panel prerequisites and limits").

## Home Assistant

With `ha_discovery.enabled: true` the bridge publishes one retained device payload to
`<prefix>/device/pydmp_<mac>/config` (HA's single-topic device discovery), keyed by the panel's MAC from `?ZX1`,
so entity ids survive restarts and IP changes. HA sees the bridge's `availability` topic. The entities:

| Entity | HA platform | Reads |
|---|---|---|
| `<area> armed`, `<area> alarm`, `<area> late` | `binary_sensor` | `<base>/area/<n>` |
| `<zone>` (faulted: `open`, `short`, `missing` on; `normal`, `low_battery` off; `bypassed`, `unused` unknown) | `binary_sensor`, with the configured device class | `<base>/zone/<n>` |
| `<zone> bypass` | `switch` with commands, else `binary_sensor` | `<base>/zone/<n>` |
| `<output>` (numbered outputs only) | `switch` with commands (on: `steady`, off: `off`), else `binary_sensor` | `<base>/output/<sss>` |
| each used `?WS` item | `binary_sensor`, device class `problem` | `<base>/system` |
| `Sensor reset`, `Silence alarm` | `button`, with commands only | - |
| each configured alarm panel | `alarm_control_panel`, with commands only | `<base>/ha/alarm/<id>/state` |

Unnamed zones and outputs appear as `Zone <n>` and `Output <sss>`. Every HA control publishes a normal command
message (with `id` `ha:<entity>`), so its result appears on `<base>/command/<name>/result` like any other.

When HA (re)starts it publishes `online` on `<prefix>/status`; the bridge then republishes the device payload
once, after a random delay of up to `jitter` seconds (several bridges do not answer at the same instant); with
`retain: false` it also republishes every state topic and `availability`, since the broker kept none. A zone or
output that disappears from the panel is removed from HA by the next payload that reaches the broker (a removal
read while the broker is down waits for the reconnect). Do not run HA discovery and the hass-dmp integration
for the same panel: you would get every entity twice.

### Alarm panels

The panel reports armed or disarmed per area, nothing else; Home, Sleep and Away are only sets of areas
("Arm `!C`": with System Arming Type HSA, Home arms `01`, Sleep `0102`, Away `010203`). pydmp has no default
mapping: an HA alarm panel exists only for a set of areas you configure, and only with commands enabled.

```yaml
mqtt:
  commands:
    enabled: true
  ha_discovery:
    enabled: true
    alarm_panels:
      - id: house                    # 1-32 of a-z 0-9 _; names the topics
        name: House
        areas: [1, 2, 3]             # 1-32, unique; DISARM disarms them all
        modes:                       # each a subset of areas, no two the same set
          armed_home: [1]
          armed_night: [1, 2]
          armed_away: [1, 2, 3]
        fallback_state: armed_custom_bypass   # required with modes: an armed set that matches no mode
        arm_flags: {bypass: false, force: false, instant: false}   # the !C flags, NNN by default
```

The state published to `<base>/ha/alarm/<id>/state`: `triggered` when a covered area has the alarm flag;
`disarmed` when no covered area is armed; the mode whose areas equal the armed covered areas exactly; otherwise
`fallback_state`. Nothing is published while a covered area is unknown. The alarm flag comes only from the `?WA`
poll (a Serial 3 event carries none), so a `Za` alarm event, or an arming event while a covered area is in
alarm, starts a poll at once; so does every command the panel accepts, since HA shows only published state.
Requests made before that poll starts share it. `ARM_HOME`, `ARM_AWAY`, `ARM_NIGHT`, `ARM_VACATION` and
`ARM_CUSTOM_BYPASS` arm the configured mode's areas (an unconfigured mode is ignored with a warning); `DISARM`
disarms every covered area; `TRIGGER` is ignored. The panel accepts `!C` for an area already armed, so arming a
larger set from a smaller one is safe. Arming never disarms: switching to a mode with fewer areas (`ARM_HOME`
while `armed_away`) succeeds and leaves the other areas armed, so the state stays `armed_away`; send `DISARM`
first. HA asks for no code (`code_arm_required: false`): the control is your broker's ACL and TLS.

### Removing the device

A component that vanished while the bridge was stopped stays in HA. To delete the whole device, stop the bridge
and run:

```bash
pydmp-mqtt --config config.yaml --purge-ha-discovery
```

It logs in to the panel once for its MAC, publishes an empty retained payload to the device's discovery topic,
and exits. The next bridge start publishes the device again.

## Docker Compose

`examples/mqtt/` runs the bridge beside a Mosquitto broker:

- `compose.yaml`: the `mosquitto` service (digest-pinned image, no anonymous access) and `pydmp-mqtt`, built
  from `Dockerfile` (`python:3.12-slim`, digest-pinned, `pydmp[mqtt]` pinned, unprivileged user).
- `config.yaml`: the bridge's config, mounted read-only; HA discovery on, commands off.
- `mosquitto/mosquitto.conf`: one listener, a password file, the ACL, persistence.
- `mosquitto/acl`: the bridge may publish under `pydmp/` and `homeassistant/`; Home Assistant reads both and
  publishes only `homeassistant/status` (a commented block lets it send commands once you enable them).
- `private/`: the secret files Compose mounts, git-ignored.

The `Dockerfile` installs `pydmp[mqtt]==2.4.0` from PyPI, so the build step of `docker compose up` fails
("Could not find a version that satisfies the requirement") until pydmp 2.4.0 is published there. The example
cannot build from a source checkout; before the release, run the bridge from the checkout instead
(`pip install -e '.[mqtt]'`, then `pydmp-mqtt --config <file>` with a config that points at your broker and
files).

Create the secret files with no secret on a command line or in shell history: `read -s` does not echo, and
`mosquitto_passwd` without `-b` prompts for the password. On Linux, Compose mounts each file with its host
owner and mode, so give each to the one container user that reads it (`10001`, the bridge's user in the
`Dockerfile`; `1883`, Mosquitto's) and make it readable by that user only. Mosquitto checks the ACL file the
same way as its password file: Mosquitto 2.0.23 warns at every start when either is readable by others or not
owned by user and group `mosquitto` (`1883`), and the warning says future versions will refuse to load it.
After the `chown`, editing `mosquitto/acl` needs `sudo`. `mosquitto/acl` is a tracked file that git can then no
longer read, so `git status` shows it as modified and a `git checkout` or `git pull` that changes it stops with
"local changes would be overwritten". To take such an update, give the file back to your user first
(`sudo chown "$USER" mosquitto/acl; chmod 644 mosquitto/acl`), run the git command, then reapply its
`chown 1883:1883` and `chmod 400`.

```bash
cd examples/mqtt
umask 077
printf 'Panel remote key: '; read -rs KEY; echo
printf '%s\n' "$KEY" > private/pydmp_remote_key; unset KEY
printf 'Broker password of user pydmp: '; read -rs PASS; echo
printf '%s\n' "$PASS" > private/mqtt_password; unset PASS
docker run --rm -it -v "$PWD/private:/p" \
  eclipse-mosquitto:2.0.23@sha256:6a332cc7a8dbe011cbc076180cbb76b37c6f0f55809682ea08e7980ef0112ad9 \
  mosquitto_passwd -c /p/mosquitto_passwd pydmp     # prompts: enter the same broker password
sudo chown 10001 private/pydmp_remote_key private/mqtt_password
sudo chown 1883:1883 private/mosquitto_passwd mosquitto/acl
sudo chmod 400 private/pydmp_remote_key private/mqtt_password private/mosquitto_passwd mosquitto/acl
# edit config.yaml: panel.host and panel.account
PANEL_FACING_IP=192.168.1.10 docker compose up -d     # this host's address on the panel's LAN
```

Add a user for Home Assistant the same way (`mosquitto_passwd /p/mosquitto_passwd homeassistant`, without
`-c`), then repeat the `chown 1883:1883` and `chmod 400` of `private/mosquitto_passwd`. The broker listens on
`127.0.0.1` only; for Home Assistant on another host set `MQTT_BIND_IP` to this host's LAN address, and add TLS
beyond a trusted LAN. The bridge reaches the broker over the Compose network without TLS, so it logs the
password-without-TLS warning at start.

The panel must reach the host on port 5001 for Serial 3 events (configure its PC Log reports to this host).
Serial 3 has no authentication: the bridge drops frames of another account, but anyone who reaches the port can
forge area and zone state. Compose publishes it only on `PANEL_FACING_IP` and refuses to start without it; also
firewall it to the panel's IP address. Docker routes a published port around the host's INPUT rules, so ufw and
firewalld zones do not filter it: add the rule to Docker's `DOCKER-USER` chain and persist it with your host's
iptables tooling, for example:

```bash
sudo iptables -I DOCKER-USER -p tcp --dport 5001 ! -s 192.168.1.20 -j DROP   # 192.168.1.20: the panel
```

Restrict port 1883 the same way when `MQTT_BIND_IP` is a LAN address.

## Limits

- One bridge per panel; one panel per bridge.
- On Windows, aiomqtt needs a selector event loop (`asyncio.WindowsSelectorEventLoopPolicy`); Linux and macOS
  need nothing.
- The HA discovery payload is one message: about 0.5 KiB per zone and 0.4 KiB per output (some 100 KiB for 200
  zones), well within Mosquitto's default limit (none).
