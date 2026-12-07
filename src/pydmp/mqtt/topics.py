"""MQTT topic names of the bridge under one base topic (:mod:`pydmp.mqtt.payloads` encodes their payloads)."""

from dataclasses import dataclass
from typing import Final, final

HA_PREFIX: Final = "homeassistant"
"""Home Assistant's default MQTT discovery prefix."""
_FORBIDDEN: Final = frozenset("+#\x00")
_ZONE_DIGITS: Final = 3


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
        ha_prefix: Home Assistant's discovery prefix (checked the same way).
    """

    base: str
    ha_prefix: str = HA_PREFIX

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

    @property
    def ha_birth(self) -> str:
        """``<ha_prefix>/status``: Home Assistant's birth (``online``) and last will (``offline``)."""
        return f"{self.ha_prefix}/status"

    def ha_device_config(self, node_id: str) -> str:
        """``<ha_prefix>/device/<node_id>/config``: the HA discovery payload of the whole device."""
        return f"{self.ha_prefix}/device/{node_id}/config"

    def ha_alarm_state(self, panel_id: str) -> str:
        """``<base>/ha/alarm/<id>/state``: the derived state of a configured HA alarm panel, retained."""
        return f"{self.base}/ha/alarm/{panel_id}/state"

    def ha_alarm_command(self, panel_id: str) -> str:
        """``<base>/ha/alarm/<id>/set``: HA alarm-panel commands (outside the ``<base>/command/+`` filter)."""
        return f"{self.base}/ha/alarm/{panel_id}/set"

    def ha_zone_bypass_command(self, zone: int) -> str:
        """``<base>/ha/zone/<n>/bypass/set``: an HA bypass switch's ``ON``/``OFF`` (one topic, two commands)."""
        return f"{self.base}/ha/zone/{zone}/bypass/set"

    def ha_zone_bypass_filter(self) -> str:
        """``<base>/ha/zone/+/bypass/set``: the one subscription of every HA bypass switch."""
        return f"{self.base}/ha/zone/+/bypass/set"

    def is_ha_command(self, topic: str) -> bool:
        """Whether ``topic`` is under ``<base>/ha/``, the bridge-owned HA command topics."""
        return topic.startswith(f"{self.base}/ha/")

    def ha_bypass_zone(self, topic: str) -> int | None:
        """The ``<n>`` of a ``<base>/ha/zone/<n>/bypass/set`` topic (1-3 digits); ``None`` for any other topic."""
        head, tail = f"{self.base}/ha/zone/", "/bypass/set"
        level = topic.removeprefix(head).removesuffix(tail)
        matched = topic.startswith(head) and topic.endswith(tail) and len(level) <= _ZONE_DIGITS
        return int(level) if matched and level.isascii() and level.isdigit() else None
