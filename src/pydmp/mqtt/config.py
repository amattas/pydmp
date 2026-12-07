"""The ``mqtt:`` section of the config file, read into a frozen :class:`MqttConfig`.

The section sits beside ``panel:`` (read by :func:`pydmp._config.settings_from`, so both front ends share one
panel path). Every key under ``mqtt:`` is checked: an unknown key is an error, never ignored. The broker
password must be a ``{env: NAME}`` or ``{file: PATH}`` reference; no secret reaches a ``repr`` or an error
message.
"""

import logging
import math
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from .. import DMPPanel
from .._config import ConfigError, PanelSettings, load_mapping, resolve_secret, settings_from
from ..safety import Tier, iter_tiered
from .commands import BINDINGS, CommandName
from .topics import validate_topic_prefix

_LOG = logging.getLogger(__name__)

type QoS = Literal[0, 1, 2]

MQTT_PORT: Final = 1883
MQTTS_PORT: Final = 8883
MAX_CLIENT_ID: Final = 23
"""Longest client id every MQTT 3.1.1 broker must accept."""
MIN_POLL: Final = 10.0
DEFAULT_POLL: Final = 30.0
DEFAULT_QUEUE: Final = 16
MAX_QUEUE: Final = 256
_QOS: Final[Mapping[object, QoS]] = {0: 0, 1: 1, 2: 2}
_MAX_PORT: Final = 65535
_MQTT_KEYS: Final = frozenset(
    {"broker", "tls", "client_id", "base_topic", "qos", "retain", "poll", "listener", "commands"}
)
_BROKER_KEYS: Final = frozenset({"host", "port", "username", "password"})
_TLS_KEYS: Final = frozenset({"ca_file", "cert_file", "key_file"})


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerConfig:
    """Where the broker is and how to log in; neither the username nor the password appears in ``repr``."""

    host: str
    port: int
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class TlsConfig:
    """TLS to the broker: the files given and the context built from them (hostname check always on)."""

    ca_file: Path | None = None
    cert_file: Path | None = None
    key_file: Path | None = None
    context: ssl.SSLContext = field(repr=False, compare=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class PollConfig:
    """How often the bridge reads the whole panel (``refresh()``), in seconds."""

    refresh: float = DEFAULT_POLL


@dataclass(frozen=True, slots=True, kw_only=True)
class ListenerConfig:
    """Where the Serial 3 listener binds (``DMPStatusServer``)."""

    host: str = "127.0.0.1"
    port: int = 5001


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandsConfig:
    """The command topics: off by default (read-only bridge), and the hazardous commands opted into by name.

    Attributes:
        enabled: Subscribe to ``<base>/command/+`` and run commands.
        hazardous: Hazardous commands that may run (each must be named; none by default).
        queue_size: Commands waiting while one runs; more are answered ``busy``.
    """

    enabled: bool = False
    hazardous: frozenset[CommandName] = frozenset()
    queue_size: int = DEFAULT_QUEUE


@dataclass(frozen=True, slots=True, kw_only=True)
class MqttConfig:
    """Everything the bridge needs: the panel, the broker and the topic layout."""

    panel: PanelSettings
    broker: BrokerConfig
    tls: TlsConfig | None
    client_id: str
    base_topic: str
    qos: QoS
    retain: bool
    poll: PollConfig
    listener: ListenerConfig | None
    commands: CommandsConfig = CommandsConfig()


def load_bridge_config(path: Path) -> MqttConfig:
    """Read the panel and ``mqtt:`` sections of the YAML file at ``path``.

    Args:
        path: The configuration file.

    Returns:
        The bridge configuration.

    Raises:
        ConfigError: The file cannot be read or parsed, the panel section is invalid, or a key under ``mqtt:``
            is missing, unknown or invalid (the message names the key path, never a secret).
    """
    raw = load_mapping(path)
    panel = settings_from(raw)
    section = _mapping(raw.get("mqtt"), "mqtt", required=True)
    _check_keys(section, _MQTT_KEYS, "mqtt")
    tls = None if "tls" not in section else _tls(_mapping(section["tls"], "mqtt.tls"))
    digits = panel.account.strip().zfill(5)
    broker = _broker(_mapping(section.get("broker"), "mqtt.broker", required=True), tls=tls is not None)
    return MqttConfig(
        panel=panel,
        broker=broker,
        tls=tls,
        client_id=_client_id(section.get("client_id", f"pydmp-{digits}")),
        base_topic=_base_topic(section.get("base_topic", f"pydmp/{digits}")),
        qos=_qos(section.get("qos", 1)),
        retain=_bool(section.get("retain", True), "mqtt.retain"),
        poll=_poll(_mapping(section.get("poll"), "mqtt.poll")),
        listener=None if "listener" not in section else _listener(_mapping(section["listener"], "mqtt.listener")),
        commands=_commands(_mapping(section.get("commands"), "mqtt.commands"), tls=tls is not None, broker=broker),
    )


def _mapping(value: object, path: str, *, required: bool = False) -> Mapping[object, object]:
    if value is None and not required:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"Invalid config: '{path}' must be a mapping")
    return value


def _check_keys(mapping: Mapping[object, object], allowed: frozenset[str], path: str) -> None:
    unknown = sorted(f"{path}.{key}" for key in mapping if key not in allowed)
    if unknown:
        raise ConfigError(f"Invalid config: unknown key {', '.join(unknown)}")


def _text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"Invalid config: '{path}' must be a non-empty string")
    return value


def _int(value: object, path: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"Invalid config: '{path}' must be an integer {low}-{high}")
    return value


def _bool(value: object, path: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"Invalid config: '{path}' must be true or false")
    return value


def _broker(mapping: Mapping[object, object], *, tls: bool) -> BrokerConfig:
    _check_keys(mapping, _BROKER_KEYS, "mqtt.broker")
    if mapping.get("host") is None:
        raise ConfigError("Invalid config: missing required key 'mqtt.broker.host'")
    password = mapping.get("password")
    if password is not None and not isinstance(password, Mapping):
        raise ConfigError("Invalid config: 'mqtt.broker.password' must be {env: NAME} or {file: PATH}, not a literal")
    username = mapping.get("username")
    if password is not None and username is None:
        raise ConfigError("Invalid config: 'mqtt.broker.password' needs 'mqtt.broker.username'")
    if password is not None and not tls:
        _LOG.warning("Config: the MQTT broker password is sent without TLS; add an 'mqtt.tls' section")
    return BrokerConfig(
        host=_text(mapping["host"], "mqtt.broker.host"),
        port=_int(mapping.get("port", MQTTS_PORT if tls else MQTT_PORT), "mqtt.broker.port", 1, _MAX_PORT),
        username=None if username is None else resolve_secret(username, key="mqtt.broker.username"),
        password=None if password is None else resolve_secret(password, key="mqtt.broker.password"),
    )


def _tls(mapping: Mapping[object, object]) -> TlsConfig:
    _check_keys(mapping, _TLS_KEYS, "mqtt.tls")
    ca_file, cert_file, key_file = (
        _file(mapping.get(key), f"mqtt.tls.{key}") for key in ("ca_file", "cert_file", "key_file")
    )
    if key_file is not None and cert_file is None:
        raise ConfigError("Invalid config: 'mqtt.tls.key_file' needs 'mqtt.tls.cert_file'")
    try:
        context = ssl.create_default_context(cafile=ca_file)
        if cert_file is not None:
            # An encrypted key gets an empty password (an error), never an interactive prompt.
            context.load_cert_chain(cert_file, key_file, password=lambda: b"")
    except (ssl.SSLError, OSError) as exc:
        raise ConfigError(f"Invalid config: cannot load the 'mqtt.tls' files ({type(exc).__name__})") from None
    return TlsConfig(ca_file=ca_file, cert_file=cert_file, key_file=key_file, context=context)


def _file(value: object, path: str) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not Path(value).is_file():
        raise ConfigError(f"Invalid config: '{path}' is not a readable file")
    return Path(value)


def _client_id(value: object) -> str:
    client_id = _text(value, "mqtt.client_id")
    if len(client_id) > MAX_CLIENT_ID:
        raise ConfigError(f"Invalid config: 'mqtt.client_id' must be at most {MAX_CLIENT_ID} characters")
    return client_id


def _base_topic(value: object) -> str:
    try:
        return validate_topic_prefix(_text(value, "mqtt.base_topic"))
    except ValueError as exc:
        raise ConfigError(f"Invalid config: 'mqtt.base_topic' {exc}") from None


def _qos(value: object) -> QoS:
    if isinstance(value, bool) or not isinstance(value, int) or value not in _QOS:
        raise ConfigError("Invalid config: 'mqtt.qos' must be 0, 1 or 2")
    return _QOS[value]


def _poll(mapping: Mapping[object, object]) -> PollConfig:
    _check_keys(mapping, frozenset({"refresh"}), "mqtt.poll")
    refresh = mapping.get("refresh", DEFAULT_POLL)
    # The chained bound is False for NaN (every comparison is) and for infinity, so both are refused.
    if isinstance(refresh, bool) or not isinstance(refresh, int | float) or not MIN_POLL <= refresh < math.inf:
        raise ConfigError(f"Invalid config: 'mqtt.poll.refresh' must be a number of seconds, at least {MIN_POLL:g}")
    return PollConfig(refresh=float(refresh))


def _commands(mapping: Mapping[object, object], *, tls: bool, broker: BrokerConfig) -> CommandsConfig:
    _check_keys(mapping, frozenset({"enabled", "hazardous", "queue_size"}), "mqtt.commands")
    commands = CommandsConfig(
        enabled=_bool(mapping.get("enabled", False), "mqtt.commands.enabled"),
        hazardous=_hazardous(mapping.get("hazardous", [])),
        queue_size=_int(mapping.get("queue_size", DEFAULT_QUEUE), "mqtt.commands.queue_size", 1, MAX_QUEUE),
    )
    if commands.enabled and not tls:
        if broker.username is None:
            _LOG.warning("MQTT commands are enabled on a broker with neither TLS nor credentials: use both, and ACLs")
        else:
            _LOG.warning("MQTT commands are enabled without TLS: the broker password and commands cross in cleartext")
    if commands.enabled and commands.hazardous:
        _LOG.info("MQTT hazardous commands enabled: %s", ", ".join(sorted(commands.hazardous)))
    return commands


def _hazardous(value: object) -> frozenset[CommandName]:
    """The ``mqtt.commands.hazardous`` names: each a command bound to a hazardous ``DMPPanel`` member."""
    path = "mqtt.commands.hazardous"
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise ConfigError(f"Invalid config: '{path}' must be a list of command names")
    tiered = {member.name for member in iter_tiered(DMPPanel) if member.tier is Tier.HAZARDOUS}
    valid = sorted(name for name, binding in BINDINGS.items() if binding.method in tiered)
    for name in value:
        if name in BINDINGS and name not in valid:
            raise ConfigError(f"Invalid config: '{path}': {name} is a normal command (no opt-in needed)")
        if name not in valid:
            shown = ", ".join(valid)
            raise ConfigError(f"Invalid config: '{path}': {name[:32]!r} is no hazardous command; valid: {shown}")
    return frozenset(CommandName(name) for name in value)


def _listener(mapping: Mapping[object, object]) -> ListenerConfig:
    _check_keys(mapping, frozenset({"host", "port"}), "mqtt.listener")
    defaults = ListenerConfig()
    return ListenerConfig(
        host=_text(mapping.get("host", defaults.host), "mqtt.listener.host"),
        port=_int(mapping.get("port", defaults.port), "mqtt.listener.port", 1, _MAX_PORT),
    )
