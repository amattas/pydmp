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
        pytest.param("s3cr3t-4", "mqtt:\n  broker:\n    port: 1883\n", "mqtt.broker.host", 0, id="missing-broker-host"),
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
            "s3cr3t-7", "mqtt:\n  broker:\n    host: b\n  retian: false\n", "mqtt.retian", 0, id="unknown-key"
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
            "K", _COMMANDS.format(name="arm"), "arm is a normal command", 0, id="commands-hazardous-normal-tier"
        ),
        # Neither a bound hazardous command nor a command at all: the message lists the valid names.
        pytest.param("K", _COMMANDS.format(name="initialize"), "valid: set_clock", 0, id="commands-hazardous-unknown"),
        # Commands on a broker with neither TLS nor credentials: anyone who can publish could disarm.
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n  commands:\n    enabled: true\n",
            {"commands.enabled": True, "commands.hazardous": frozenset()},
            1,
            id="commands-insecure-warning",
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
    config_file.write_text(_PANEL.format(key=key.replace("REF_FILE", str(ref_file))) + mqtt)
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
