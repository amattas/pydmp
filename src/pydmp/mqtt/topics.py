"""MQTT topic names of the bridge, under one base topic."""

from typing import Final

_FORBIDDEN: Final = frozenset("+#\x00")


def validate_topic_prefix(prefix: str) -> str:
    """Check that ``prefix`` can head every bridge topic.

    Args:
        prefix: The base topic, e.g. ``"pydmp/00001"``.

    Returns:
        ``prefix`` unchanged.

    Raises:
        ValueError: It is empty, holds a wildcard (``+``, ``#``) or NUL, starts with ``$`` (broker-reserved) or
            starts or ends with ``/``.
    """
    if not prefix or _FORBIDDEN & set(prefix):
        raise ValueError("must be a non-empty topic without '+', '#' or NUL")
    if prefix.startswith("$"):
        raise ValueError("must not start with '$' (reserved by the broker)")
    if prefix.startswith("/") or prefix.endswith("/"):
        raise ValueError("must not start or end with '/'")
    return prefix
