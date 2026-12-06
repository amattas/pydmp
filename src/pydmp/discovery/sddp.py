"""SDDP discovery datagrams (docs/protocol.md "Discovery (SDDP)"): parse, filter and map to a panel.

Pure: no I/O, no clock and no logging; every function takes the untrusted datagram and returns ``None``
instead of raising.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, final

SDDP_GROUP: Final = "239.255.255.250"
"""The SDDP multicast group."""
SDDP_PORT: Final = 1902
"""The SDDP UDP port."""
MAX_DATAGRAM: Final = 512
"""Longest datagram read; longer ones are dropped, as the panel drops them."""
DEFAULT_MAX_AGE: Final = 90
"""``Max-Age`` in seconds when a datagram carries none (the reference sample's value)."""
MAX_AGE_CAP: Final = 1800
"""Longest ``Max-Age`` honoured, in seconds."""
MAX_PANELS: Final = 64
"""Most panels tracked at once."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SddpMessage:
    """One parsed SDDP datagram.

    Attributes:
        start_line: ``NOTIFY ALIVE SDDP/1.0`` or ``SDDP/1.0 200 OK``.
        headers: Header values by lower-cased name, unquoted; the first occurrence of a name wins.
    """

    start_line: str
    headers: Mapping[str, str]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class DiscoveredPanel:
    """A DMP panel found over SDDP; hashable, and equal when every field but ``last_seen`` is.

    Attributes:
        host: The IP address the datagram came from.
        mac: The MAC address from ``Host``, 12 lowercase hex digits (equal to ``PanelIdentity.mac``).
        model: The ``Host`` prefix upper-cased, e.g. ``"XR150"`` (not ``PanelIdentity.model``).
        sddp_type: The ``Type`` value verbatim, e.g. ``"dmp:security:XR150"``.
        max_age: Seconds the announcement stays valid.
        last_seen: When it was last seen, on the listener's monotonic clock.
    """

    host: str
    mac: str
    model: str
    sddp_type: str
    max_age: int
    last_seen: float = field(compare=False)


def parse_sddp(datagram: bytes) -> SddpMessage | None:
    """Parse one SDDP datagram.

    Args:
        datagram: The untrusted datagram.

    Returns:
        The message, or ``None`` for anything that is not a well-formed ``NOTIFY ALIVE`` or ``200 OK``.
    """
    del datagram
    return None


def panel_from_message(msg: SddpMessage, *, source: str, seen_at: float) -> DiscoveredPanel | None:
    """Map a parsed message to the DMP panel it announces.

    Args:
        msg: The parsed message.
        source: The IP address the datagram came from.
        seen_at: When it arrived (monotonic seconds).

    Returns:
        The panel, or ``None`` when the message is not a DMP security panel's.
    """
    del msg, source, seen_at
    return None
