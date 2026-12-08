"""Scalar checks of the ``mqtt:`` config section, shared by ``config`` and ``ha_config``.

Every error is a :class:`pydmp._config.ConfigError` whose message names the key path and the rule, never a
value (a value may be a secret).
"""

from collections.abc import Mapping

from .._config import ConfigError


def mapping(value: object, path: str, *, required: bool = False) -> Mapping[object, object]:
    """Return ``value`` as a mapping; ``None`` is ``{}`` unless ``required``.

    Raises:
        ConfigError: If it is not a mapping.
    """
    if value is None and not required:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"Invalid config: '{path}' must be a mapping")
    return value


def check_keys(section: Mapping[object, object], allowed: frozenset[str], path: str) -> None:
    """Reject any key of ``section`` not in ``allowed``.

    Raises:
        ConfigError: Naming every unknown key.
    """
    unknown = sorted(f"{path}.{key}" for key in section if key not in allowed)
    if unknown:
        raise ConfigError(f"Invalid config: unknown key {', '.join(unknown)}")


def text(value: object, path: str) -> str:
    """Return ``value`` as a non-empty string.

    Raises:
        ConfigError: If it is not one.
    """
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"Invalid config: '{path}' must be a non-empty string")
    return value


def integer(value: object, path: str, low: int, high: int) -> int:
    """Return ``value`` as an integer in ``low``-``high`` (``true`` is no integer).

    Raises:
        ConfigError: If it is not one.
    """
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"Invalid config: '{path}' must be an integer {low}-{high}")
    return value


def boolean(value: object, path: str) -> bool:
    """Return ``value`` as ``true`` or ``false``.

    Raises:
        ConfigError: If it is neither.
    """
    if not isinstance(value, bool):
        raise ConfigError(f"Invalid config: '{path}' must be true or false")
    return value
