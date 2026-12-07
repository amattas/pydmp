"""MQTT topic names of the bridge under one base topic (:mod:`pydmp.mqtt.payloads` encodes their payloads)."""

from dataclasses import dataclass
from typing import Final, final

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


@final
@dataclass(frozen=True, slots=True)
class Topics:
    """Every topic of one bridge, under ``base`` (checked by :func:`validate_topic_prefix`).

    Attributes:
        base: The base topic, e.g. ``"pydmp/00001"``.
    """

    base: str

    @property
    def availability(self) -> str:
        """``<base>/availability``: ``online``/``offline``, retained, and the last will."""
        return f"{self.base}/availability"

    @property
    def identity(self) -> str:
        """``<base>/identity``: the panel's identity, retained."""
        return f"{self.base}/identity"

    @property
    def system(self) -> str:
        """``<base>/system``: the ``?WS`` items, retained."""
        return f"{self.base}/system"

    @property
    def event(self) -> str:
        """``<base>/event``: every Serial 3 event, never retained."""
        return f"{self.base}/event"

    def area(self, number: int) -> str:
        """``<base>/area/<number>``, retained."""
        return f"{self.base}/area/{number}"

    def zone(self, number: int) -> str:
        """``<base>/zone/<number>``, retained."""
        return f"{self.base}/zone/{number}"

    def output(self, selector: str) -> str:
        """``<base>/output/<selector>`` (``001``, ``D01``), retained."""
        return f"{self.base}/output/{selector}"

    def command_filter(self) -> str:
        """``<base>/command/+``: the one subscription; ``+`` is one level, so results never come back to it."""
        return f"{self.base}/command/+"

    def command_topic(self, name: str) -> str:
        """``<base>/command/<name>``: where clients publish a command (never retained)."""
        return f"{self.base}/command/{name}"

    def command_name(self, topic: str) -> str | None:
        """The ``<name>`` level of a ``<base>/command/<name>`` topic; ``None`` for any other topic."""
        prefix = self.command_topic("")
        name = topic.removeprefix(prefix)
        return name if topic.startswith(prefix) and name and "/" not in name else None

    def result_topic(self, name: str) -> str:
        """``<base>/command/<name>/result``: one JSON result per command, never retained."""
        return f"{self.command_topic(name)}/result"
