"""Configuration shared by the front ends (``pydmp`` CLI, ``pydmp-mqtt``): settings, errors and exit codes.

Imports only the standard library, ``yaml`` and public ``pydmp`` names (no click, rich or MQTT client), so
both front ends can use it.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import yaml

from . import DEFAULT_PORT
from . import exceptions as exc_

FALLBACK_EXIT_CODE: Final = 1
"""Exit status of a failure no ``EXIT_CODES`` entry covers, config errors included (2 is a usage error)."""

EXIT_CODES: Final[Mapping[type[exc_.DMPError], int]] = MappingProxyType(
    {
        exc_.DMPConnectionError: 3,
        exc_.DMPAuthenticationError: 4,
        exc_.DMPSessionExpiredError: 5,
        exc_.DMPTimeoutError: 6,
        exc_.DMPProtocolError: 7,
        exc_.DMPInvalidResponseError: 8,
        exc_.DMPCommandError: 9,
        exc_.DMPCommandRejectedError: 10,
        exc_.DMPCommandNAKError: 11,
        exc_.DMPAreaError: 12,
        exc_.DMPArmRefusedError: 13,
        exc_.DMPZoneError: 14,
        exc_.DMPOutputError: 15,
        exc_.DMPInvalidParameterError: 16,
        exc_.DMPUnsupportedFirmwareError: 17,
        exc_.DMPHazardousDisabledError: 18,
        exc_.DMPDiscoveryError: 19,
    }
)
"""Exit status per ``DMPError`` subclass (docs/guide/cli.md). Codes are never renumbered; new classes append."""


def exit_code_for(error: BaseException) -> int:
    """Return the exit status for ``error``: its most specific ``EXIT_CODES`` class along the MRO.

    Args:
        error: The command failure.

    Returns:
        The mapped code, or ``FALLBACK_EXIT_CODE`` for anything ``EXIT_CODES`` does not cover.
    """
    codes: Mapping[type, int] = EXIT_CODES
    return next((codes[cls] for cls in type(error).__mro__ if cls in codes), FALLBACK_EXIT_CODE)


DEFAULT_TIMEOUT: Final = 10.0
_INVALID_SHAPE: Final = (
    "Invalid config. Expected mapping with 'panel' section, e.g.\n"
    "panel:\n  host: 192.168.1.100\n  account: '00001'\n  remote_key: 'YOURKEY'"
)
_INVALID_NUMBER: Final = "Invalid config: 'port' must be an integer and 'timeout' a number"
_REF_KINDS: Final = frozenset({"env", "file"})

type SecretRef = str | Mapping[str, str]
"""A secret in the config: a literal, ``{env: NAME}`` (an environment variable) or ``{file: PATH}``."""


class ConfigError(ValueError):
    """The CLI configuration file cannot be read, parsed or understood."""


class ConfigNotFoundError(ConfigError):
    """The CLI configuration file does not exist."""


def config_not_found(path: Path) -> str:
    """Return the message for a configuration file that does not exist at ``path``."""
    return f"Config file not found: {path}"


@dataclass(frozen=True, slots=True, kw_only=True)
class PanelSettings:
    """Connection settings for one panel; the remote key never appears in ``repr``."""

    host: str
    account: str
    remote_key: str = field(repr=False)
    port: int
    timeout: float


def resolve_secret(ref: object, *, key: str) -> str:
    """Return the secret a config value names: a literal, ``{env: NAME}`` or ``{file: PATH}``.

    A file is read once; its trailing line break is removed. No error message carries the secret.

    Args:
        ref: The config value.
        key: Its key path for error messages, e.g. ``"mqtt.broker.password"``.

    Returns:
        The secret.

    Raises:
        ConfigError: The value is neither a string nor one ``env``/``file`` reference, the variable is not set,
            or the file cannot be read.
    """
    if isinstance(ref, str):
        return ref
    if not isinstance(ref, Mapping) or len(ref) != 1 or not set(ref) <= _REF_KINDS:
        raise ConfigError(f"Invalid config: '{key}' must be a string, {{env: NAME}} or {{file: PATH}}")
    (kind, name), *_ = ref.items()
    if not isinstance(name, str) or not name:
        raise ConfigError(f"Invalid config: '{key}' {kind} reference must name a {kind}")
    if kind == "env":
        value = os.environ.get(name)
        if value is None:
            raise ConfigError(f"Invalid config: '{key}' names environment variable {name}, which is not set")
        return value
    try:
        return Path(name).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Invalid config: cannot read the '{key}' file {name} ({type(exc).__name__})") from None


def load_mapping(path: Path) -> Mapping[str, object]:
    """Read the YAML file at ``path``, which must hold a mapping at the top.

    Args:
        path: The configuration file.

    Returns:
        The top-level mapping.

    Raises:
        ConfigNotFoundError: The file does not exist.
        ConfigError: As for :func:`load_settings`, or the top level is not a mapping.
    """
    raw = _read_yaml(path)
    if not isinstance(raw, dict):
        raise ConfigError(_INVALID_SHAPE)
    return raw


def load_settings(path: Path) -> PanelSettings:
    """Read the panel settings from the YAML file at ``path``.

    Args:
        path: The configuration file.

    Returns:
        The settings of the one configured panel.

    Raises:
        ConfigNotFoundError: The file does not exist (a missing file or directory on its path).
        ConfigError: The file is unreadable (a directory, no permission on it or its directory, not UTF-8), is
            not valid YAML (the message names only the line and column, never the offending text, which may
            hold the remote key), holds a value that cannot be built (an impossible date, nesting too deep),
            has an unknown shape or a ``remote_key`` reference that cannot be resolved.
    """
    return settings_from(_read_yaml(path))


def settings_from(raw: object) -> PanelSettings:
    """Build the panel settings from a parsed config document.

    Args:
        raw: ``{panel: {...}}``, a top-level panel mapping or a one-element list of either.

    Returns:
        The settings.

    Raises:
        ConfigError: The document has an unknown shape, a bad number or an unresolvable ``remote_key``.
    """
    settings = _normalize_config(raw)
    if settings is None:
        raise ConfigError(_INVALID_SHAPE)
    return settings


def _read_yaml(path: Path) -> object:
    import yaml

    try:
        with path.open(encoding="utf-8") as stream:
            raw: object = yaml.safe_load(stream)
    except (FileNotFoundError, NotADirectoryError):
        raise ConfigNotFoundError(config_not_found(path)) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read config file: {path} ({type(exc).__name__})") from None
    except yaml.YAMLError as exc:
        raise ConfigError(_parse_error(exc)) from None
    except (ValueError, RecursionError):
        # Valid YAML whose value cannot be built, e.g. a timestamp in month 13; never echo the text.
        raise ConfigError("Error parsing config") from None
    return raw


def _parse_error(exc: "yaml.YAMLError") -> str:
    import yaml

    mark = exc.problem_mark if isinstance(exc, yaml.MarkedYAMLError) else None
    if mark is None:
        return "Error parsing config"
    return f"Error parsing config: line {mark.line + 1}, column {mark.column + 1}"


def _normalize_config(raw: object) -> PanelSettings | None:
    """Accept ``{panel: {...}}``, a top-level mapping or a one-element list of either; ``None`` otherwise."""
    data = raw[0] if isinstance(raw, list) and raw else raw
    if not isinstance(data, dict):
        return None
    panel = data.get("panel")
    return _coerce(panel if isinstance(panel, dict) else data)


def _coerce(mapping: Mapping[object, object]) -> PanelSettings | None:
    """Build the settings; a missing or empty ``host``/``account`` is an unknown shape, an empty key is blank."""
    host, account, remote_key = mapping.get("host"), mapping.get("account"), mapping.get("remote_key")
    if host is None or account is None or not str(host).strip() or not str(account).strip():
        return None
    key = remote_key if isinstance(remote_key, Mapping) else "" if remote_key is None else str(remote_key)
    key = resolve_secret(key, key="panel.remote_key")
    try:
        return PanelSettings(
            host=str(host),
            account=str(account),
            remote_key=key,
            port=_port(mapping.get("port")),
            timeout=float(str(mapping.get("timeout", DEFAULT_TIMEOUT))),
        )
    except ValueError:
        raise ConfigError(_INVALID_NUMBER) from None


def _port(raw: object) -> int:
    """Return the configured port: the default when absent or blank, an integral float as its integer.

    Raises:
        ValueError: ``raw`` is not an integer (a fraction, text or a boolean).
    """
    if isinstance(raw, float) and raw.is_integer():
        return int(raw)
    text = "" if raw is None else str(raw).strip()
    return int(text) if text else DEFAULT_PORT
