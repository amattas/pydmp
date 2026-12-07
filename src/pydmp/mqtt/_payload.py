"""MQTT command payload shape: size, JSON decoding, the ``id`` and per-key type checks.

Pure (no I/O). A payload is at most ``MAX_PAYLOAD`` bytes, UTF-8, one JSON object, no ``NaN``/``Infinity``,
no duplicate key, and every key has an exact type (``true`` is not an integer). A shape error names the key
and the rule, never a value, and is raised ``from None`` so no ``json`` error quoting the document is chained
to it.
"""

import json
import re
from collections.abc import Mapping
from typing import Final, override

from .. import DMPInvalidParameterError

MAX_PAYLOAD: Final = 1024
"""Largest command payload in bytes; checked before decoding."""
PAYLOAD_FIELD: Final = "payload"
"""The ``field`` of an error about the payload as a whole (size, encoding, JSON, not an object)."""
_ID: Final = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_KEY: Final = re.compile(r"[a-z][a-z_]{0,31}")
"""An unknown key echoed in ``field``: no digit, so a code a client put in key position is never echoed."""

type Fields = Mapping[str, object]


class CommandPayloadError(DMPInvalidParameterError):
    """A command payload has the wrong shape.

    Attributes:
        field: The key at fault, or ``"payload"`` for the document as a whole; never a value.
        rule: What the key must be.
        request_id: The payload's valid ``id``, when it was read before the error.
    """

    def __init__(self, field: str, rule: str, *, request_id: str | None = None) -> None:
        """Create the error.

        Args:
            field: The key at fault (or ``"payload"``).
            rule: What it must be.
            request_id: The payload's ``id``, if already read.
        """
        self.field, self.rule, self.request_id = field, rule, request_id
        super().__init__(f"{field}: must be {rule}")

    @override
    def __reduce__(self) -> tuple[object, ...]:
        """Pickle with the field and rule, not the message.

        Returns:
            The reconstruction recipe (the ``id`` is not kept).
        """
        return type(self), (self.field, self.rule)


def only(fields: Fields, *allowed: str) -> None:
    """Refuse a key other than ``id`` and ``allowed``, named only when it looks like a key (never echoed)."""
    for key in fields:
        if key != "id" and key not in allowed:
            raise CommandPayloadError(key if _KEY.fullmatch(key) else "<key>", "absent (unknown key)")


def integer(fields: Fields, key: str) -> int:
    """``fields[key]`` as an ``int`` (not a ``bool``)."""
    value = fields.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandPayloadError(key, "an integer")
    return value


def flag(fields: Fields, key: str) -> bool:
    """``fields[key]`` as a ``bool``; ``False`` when absent."""
    value = fields.get(key, False)
    if not isinstance(value, bool):
        raise CommandPayloadError(key, "true or false")
    return value


def int_list(fields: Fields, key: str) -> list[int]:
    """``fields[key]`` as a list of ``int`` (no ``bool``)."""
    value = fields.get(key)
    if not isinstance(value, list) or not all(type(item) is int for item in value):
        raise CommandPayloadError(key, "a list of integers")
    return list(value)


def _reject_constant(name: str) -> object:
    raise ValueError(name)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("duplicate key")
    return document


def decode(payload: bytes) -> dict[str, object]:
    """The payload's JSON object; an empty payload is ``{}``.

    Raises:
        CommandPayloadError: If the payload is too large, not UTF-8 JSON or not an object (field ``payload``).
    """
    if len(payload) > MAX_PAYLOAD:
        raise CommandPayloadError(PAYLOAD_FIELD, f"at most {MAX_PAYLOAD} bytes")
    if not payload:
        return {}
    try:
        text = payload.decode("utf-8")
        document: object = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise CommandPayloadError(PAYLOAD_FIELD, "a UTF-8 JSON object") from None
    if not isinstance(document, dict):
        raise CommandPayloadError(PAYLOAD_FIELD, "a JSON object")
    return document


def valid_id(fields: Fields) -> str | None:
    """The payload's ``id`` when it matches ``[A-Za-z0-9._:-]{1,64}``, else ``None``."""
    raw = fields.get("id")
    return raw if isinstance(raw, str) and _ID.fullmatch(raw) else None
