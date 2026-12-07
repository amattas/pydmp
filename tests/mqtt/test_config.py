"""The ``mqtt:`` config section: defaults, credential references and strict validation."""

import logging
import operator
from pathlib import Path

import pytest

from pydmp._config import ConfigError
from pydmp.mqtt.config import load_bridge_config

_PANEL = "panel:\n  host: 10.0.0.5\n  account: '1'\n  remote_key: {key}\n"
_SENTINELS = tuple(f"s3cr3t-{row}" for row in range(1, 12))


@pytest.mark.parametrize(
    ("key", "mqtt", "expected"),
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
            },
            id="minimal-defaults",
        ),
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n    username: s3cr3t-9\n    password: {env: PYDMP_TEST_MQTT_PASSWORD}\n",
            {"broker.username": "s3cr3t-9", "broker.password": "s3cr3t-2"},
            id="password-env",
        ),
        pytest.param(
            "{file: REF_FILE}",
            "mqtt:\n  broker:\n    host: b\n",
            {"panel.remote_key": "s3cr3t-3"},
            id="panel-key-file",
        ),
        pytest.param(
            "s3cr3t-4",
            "mqtt:\n  broker:\n    port: 1883\n",
            "mqtt.broker.host",
            id="missing-broker-host",
        ),
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n    password: s3cr3t-5\n",
            "mqtt.broker.password",
            id="literal-password",
        ),
        pytest.param(
            "s3cr3t-6",
            "mqtt:\n  broker:\n    host: b\n  base_topic: home/#\n",
            "mqtt.base_topic",
            id="wildcard-base-topic",
        ),
        pytest.param(
            "s3cr3t-7",
            "mqtt:\n  broker:\n    host: b\n  retian: false\n",
            "mqtt.retian",
            id="unknown-key",
        ),
        pytest.param(
            "s3cr3t-8",
            "mqtt:\n  broker:\n    host: b\n  tls:\n    ca_file: /nonexistent/ca.pem\n",
            "mqtt.tls.ca_file",
            id="tls-ca-missing",
        ),
        # NaN passes a plain `< 10` check, and sleep(nan) returns at once: polls would run back to back.
        pytest.param(
            "s3cr3t-10",
            "mqtt:\n  broker:\n    host: b\n  poll:\n    refresh: .nan\n",
            "mqtt.poll.refresh",
            id="poll-nan",
        ),
        # MQTT 3.1.1 sends no password without a username; aiomqtt would silently log in anonymously.
        pytest.param(
            "s3cr3t-11",
            "mqtt:\n  broker:\n    host: b\n    password: {env: PYDMP_TEST_MQTT_PASSWORD}\n",
            "'mqtt.broker.password' needs 'mqtt.broker.username'",
            id="password-without-username",
        ),
        pytest.param(
            "K",
            "mqtt:\n  broker:\n    host: b\n    username: u\n    password: {env: ''}\n",
            "'mqtt.broker.password' env reference must not be empty",
            id="empty-env-reference",
        ),
    ],
)
def test_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    key: str,
    mqtt: str,
    expected: dict[str, object] | str,
) -> None:
    ref_file = tmp_path / "remote_key.txt"
    ref_file.write_text("s3cr3t-3\n")
    monkeypatch.setenv("PYDMP_TEST_MQTT_PASSWORD", "s3cr3t-2")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        _PANEL.format(key=key.replace("REF_FILE", str(ref_file))) + mqtt
    )
    caplog.set_level(logging.DEBUG)

    if isinstance(expected, str):
        with pytest.raises(ConfigError) as raised:
            load_bridge_config(config_file)
        shown = str(raised.value)
        assert expected in shown
    else:
        config = load_bridge_config(config_file)
        assert {
            path: operator.attrgetter(path)(config) for path in expected
        } == expected
        shown = repr(config)
        # No row sets mqtt.tls, so a broker password always travels in clear text: one warning says so.
        cleartext = [
            r
            for r in caplog.records
            if r.levelno == logging.WARNING and "without TLS" in r.getMessage()
        ]
        assert len(cleartext) == (config.broker.password is not None)
    assert not [
        secret for secret in _SENTINELS if secret in shown or secret in caplog.text
    ]
