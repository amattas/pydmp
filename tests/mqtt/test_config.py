"""The ``mqtt:`` config section: defaults, credential references and strict validation."""

import logging
import operator
from pathlib import Path

import pytest
from pydmp.mqtt.config import load_bridge_config

from pydmp._config import ConfigError

_PANEL = "panel:\n  host: 10.0.0.5\n  account: '1'\n  remote_key: {key}\n"
_SECRET_FILE = "secret.txt"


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
            "mqtt:\n  broker:\n    host: b\n    username: bridge\n    password: {env: PYDMP_TEST_MQTT_PASSWORD}\n",
            {"broker.username": "bridge", "broker.password": "s3cr3t-2"},
            id="password-env",
        ),
        pytest.param(
            "{file: SECRET_FILE}",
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
    ],
)
def test_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    key: str,
    mqtt: str,
    expected: dict[str, object] | str,
) -> None:
    secret_file = tmp_path / _SECRET_FILE
    secret_file.write_text("s3cr3t-3\n")
    monkeypatch.setenv("PYDMP_TEST_MQTT_PASSWORD", "s3cr3t-2")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(_PANEL.format(key=key.replace("SECRET_FILE", str(secret_file))) + mqtt)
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
    for secret in (
        "s3cr3t-1",
        "s3cr3t-2",
        "s3cr3t-3",
        "s3cr3t-4",
        "s3cr3t-5",
        "s3cr3t-6",
        "s3cr3t-7",
        "s3cr3t-8",
    ):
        assert secret not in shown
        assert secret not in caplog.text
