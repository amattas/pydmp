"""The ``mqtt:`` config section: defaults, credential references and strict validation."""

import logging
import operator
from pathlib import Path

import pytest

from pydmp._config import ConfigError
from pydmp.mqtt.config import load_bridge_config

_PANEL = "panel:\n  host: 10.0.0.5\n  account: '1'\n  remote_key: {key}\n"
_SENTINELS = tuple(f"s3cr3t-{row}" for row in range(1, 12))
_COMMANDS = "mqtt:\n  broker:\n    host: b\n  commands:\n    enabled: true\n    hazardous: [{name}]\n"
_HA = "mqtt:\n  broker:\n    host: b\n  commands:\n    enabled: {on}\n  ha_discovery:\n    enabled: true\n    {extra}\n"
_P = "{id: house, name: House, areas: [1, 2]"  # an alarm panel; each row closes it with its own keys
_P0 = "'mqtt.ha_discovery.alarm_panels[0]"
_EXAMPLE = Path(__file__).parents[2] / "examples" / "mqtt" / "config.yaml"


def _ha(extra: str, *, commands: bool = True) -> str:
    return _HA.format(on=str(commands).lower(), extra=extra)


@pytest.mark.parametrize(
    ("key", "mqtt", "expected", "warnings"),
    [
        pytest.param(
            "s3cr3t-1",
            "mqtt:\n  broker:\n    host: broker.lan\n",
            {
                "panel.host": "10.0.0.5",
                "panel.remote_key": "s3cr3t-1",
                "broker.host": "broker.lan",
                "broker.port": 1883,
                "broker.username": None,
                "broker.password": None,
                "tls": None,
                "client_id": "pydmp-00001",
                "base_topic": "pydmp/00001",
                "qos": 1,
                "retain": True,
                "poll.refresh": 30.0,
                "listener": None,
                "commands.enabled": False,
                "commands.hazardous": frozenset(),
                "commands.queue_size": 16,
            },
            0,
            id="minimal-defaults",
        ),
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n    username: s3cr3t-9\n    password: {env: PYDMP_TEST_MQTT_PASSWORD}\n",
            {"broker.username": "s3cr3t-9", "broker.password": "s3cr3t-2"},
            1,
            id="password-env",
        ),
        pytest.param(
            "{file: REF_FILE}",
            "mqtt:\n  broker:\n    host: b\n",
            {"panel.remote_key": "s3cr3t-3"},
            0,
            id="panel-key-file",
        ),
        pytest.param(
            "s3cr3t-4",
            "mqtt:\n  broker:\n    port: 1883\n",
            "mqtt.broker.host",
            0,
            id="missing-broker-host",
        ),
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n    password: s3cr3t-5\n",
            "mqtt.broker.password",
            0,
            id="literal-password",
        ),
        pytest.param(
            "s3cr3t-6",
            "mqtt:\n  broker:\n    host: b\n  base_topic: home/#\n",
            "mqtt.base_topic",
            0,
            id="wildcard-base-topic",
        ),
        pytest.param(
            "s3cr3t-7",
            "mqtt:\n  broker:\n    host: b\n  retian: false\n",
            "mqtt.retian",
            0,
            id="unknown-key",
        ),
        pytest.param(
            "s3cr3t-8",
            "mqtt:\n  broker:\n    host: b\n  tls:\n    ca_file: /nonexistent/ca.pem\n",
            "mqtt.tls.ca_file",
            0,
            id="tls-ca-missing",
        ),
        # A hazardous command with an MQTT binding is opted into by name (and the panel allows hazardous).
        pytest.param(
            "K",
            _COMMANDS.format(name="set_clock"),
            {"commands.enabled": True, "commands.hazardous": frozenset({"set_clock"})},
            1,
            id="commands-hazardous-known",
        ),
        # A normal command needs no opt-in: naming one is a mistake, not a no-op.
        pytest.param(
            "K",
            _COMMANDS.format(name="arm"),
            "arm is a normal command",
            0,
            id="commands-hazardous-normal-tier",
        ),
        # Neither a bound hazardous command nor a command at all: the message lists the valid names.
        pytest.param(
            "K",
            _COMMANDS.format(name="initialize"),
            "valid: set_clock",
            0,
            id="commands-hazardous-unknown",
        ),
        # A hazardous member listed as not exposed (NOT_EXPOSED) is no command either.
        pytest.param(
            "K",
            _COMMANDS.format(name="write_user"),
            "valid: set_clock",
            0,
            id="commands-hazardous-not-exposed",
        ),
        # Commands on a broker with neither TLS nor credentials: anyone who can publish could disarm.
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n  commands:\n    enabled: true\n",
            {"commands.enabled": True, "commands.hazardous": frozenset()},
            1,
            id="commands-insecure-warning",
        ),
        # mqtt.ha_discovery: each rule names its key path. Area numbers: protocol.md "Panel prerequisites and
        # limits" (XR550: 32 areas). Rows with commands on and no TLS or credentials log the insecure warning.
        pytest.param(
            "K",
            _ha("alarm_panels: [{id: house, name: House, areas: [1, 33]}]"),
            f"{_P0}.areas' must be unique area numbers 1-32",
            1,
            id="area-1-32",
        ),
        pytest.param(
            "K",
            _ha(f"alarm_panels: [{_P}, modes: {{armed_away: [1, 3]}}, fallback_state: armed_custom_bypass}}]"),
            f"{_P0}.modes.armed_away' must be a subset of its areas",
            1,
            id="mode-subset",
        ),
        # Two modes with one area set could never be shown: the state would always be the fallback.
        pytest.param(
            "K",
            _ha(f"alarm_panels: [{_P}, modes: {{armed_home: [1], armed_night: [1]}}, fallback_state: armed_away}}]"),
            f"{_P0}.modes.armed_night' must differ from every other mode's areas",
            1,
            id="duplicate-mode-areas",
        ),
        pytest.param(
            "K",
            _ha(f"alarm_panels: [{_P}, modes: {{armed_party: [1]}}, fallback_state: armed_custom_bypass}}]"),
            f"{_P0}.modes' keys must be armed_away, armed_custom_bypass, armed_home, armed_night or armed_vacation",
            1,
            id="ha-arm-state",
        ),
        pytest.param(
            "K",
            _ha("alarm_panels: [{id: House, name: House, areas: [1]}]"),
            f"{_P0}.id' must be 1-32 of a-z 0-9 _",
            1,
            id="slug",
        ),
        pytest.param(
            "K",
            _ha(f"alarm_panels: [{_P}, modes: {{armed_home: [1]}}}}]"),
            "missing required key 'mqtt.ha_discovery.alarm_panels[0].fallback_state'",
            1,
            id="fallback-required",
        ),
        # Two panels with one id would share their state and command topics.
        pytest.param(
            "K",
            _ha(f"alarm_panels: [{_P}}}, {_P}}}]"),
            "'mqtt.ha_discovery.alarm_panels[1].id' must be unique",
            1,
            id="duplicate-panel-id",
        ),
        # An alarm panel is a command surface: the read-only default (mqtt.commands off) wins.
        pytest.param(
            "K",
            _ha(f"alarm_panels: [{_P}}}]", commands=False),
            "'mqtt.ha_discovery.alarm_panels' needs 'mqtt.commands.enabled: true'",
            0,
            id="alarm-panels-need-commands",
        ),
        # A wildcard prefix would turn the <prefix>/status subscription into a broker-wide filter.
        pytest.param(
            "K",
            _ha("prefix: 'ha/#'", commands=False),
            "'mqtt.ha_discovery.prefix' must be a non-empty topic without '+', '#' or NUL",
            0,
            id="ha-prefix-wildcard",
        ),
        # The shipped Compose example loads, its /run/secrets files read from tmp_path.
        pytest.param(
            "EXAMPLE",
            "",
            {
                "panel.remote_key": "s3cr3t-3",
                "broker.host": "mosquitto",
                "broker.username": "pydmp",
                "broker.password": "s3cr3t-2",
                "listener.host": "0.0.0.0",  # noqa: S104 - inside the container; compose maps the port
                "commands.enabled": False,
                "ha_discovery.enabled": True,
            },
            1,  # the password without TLS warning: the example's broker is on the Compose network only
            id="example-config-loads",
        ),
        # Credentials without TLS: the password and every command cross the network in cleartext.
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n    username: bridge\n    password: {env: PYDMP_TEST_MQTT_PASSWORD}\n"
            "  commands:\n    enabled: true\n",
            {"commands.enabled": True, "broker.username": "bridge"},
            2,
            id="commands-plaintext-credentials-warning",
        ),
        # NaN passes a plain `< 10` check, and sleep(nan) returns at once: polls would run back to back.
        pytest.param(
            "s3cr3t-10",
            "mqtt:\n  broker:\n    host: b\n  poll:\n    refresh: .nan\n",
            "mqtt.poll.refresh",
            0,
            id="poll-nan",
        ),
        # MQTT 3.1.1 sends no password without a username; aiomqtt would silently log in anonymously.
        pytest.param(
            "s3cr3t-11",
            "mqtt:\n  broker:\n    host: b\n    password: {env: PYDMP_TEST_MQTT_PASSWORD}\n",
            "'mqtt.broker.password' needs 'mqtt.broker.username'",
            0,
            id="password-without-username",
        ),
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n    username: u\n    password: {env: ''}\n",
            "'mqtt.broker.password' env reference must not be empty",
            1,
            id="empty-env-reference",
        ),
    ],
)
def test_config(  # noqa: PLR0913 - three fixtures plus the four row columns
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    key: str,
    mqtt: str,
    expected: dict[str, object] | str,
    warnings: int,
) -> None:
    ref_file = tmp_path / "remote_key.txt"
    ref_file.write_text("s3cr3t-3\n")
    monkeypatch.setenv("PYDMP_TEST_MQTT_PASSWORD", "s3cr3t-2")
    config_file = tmp_path / "config.yaml"
    text = _PANEL.format(key=key.replace("REF_FILE", str(ref_file))) + mqtt
    if key == "EXAMPLE":
        (tmp_path / "pydmp_remote_key").write_text("s3cr3t-3\n")
        (tmp_path / "mqtt_password").write_text("s3cr3t-2\n")
        text = _EXAMPLE.read_text().replace("/run/secrets/", f"{tmp_path}/")
    config_file.write_text(text)
    caplog.set_level(logging.DEBUG)

    if isinstance(expected, str):
        with pytest.raises(ConfigError) as raised:
            load_bridge_config(config_file)
        shown = str(raised.value)
        assert expected in shown
    else:
        config = load_bridge_config(config_file)
        assert {path: operator.attrgetter(path)(config) for path in expected} == expected
        shown = repr(config)
        # No row sets mqtt.tls, so a broker password always travels in clear text: one warning says so.
        cleartext = [r for r in caplog.records if "password is sent without TLS" in r.getMessage()]
        assert len(cleartext) == (config.broker.password is not None)
    assert sum(record.levelno == logging.WARNING for record in caplog.records) == warnings
    assert not [secret for secret in _SENTINELS if secret in shown or secret in caplog.text]
