"""SDDP discovery datagrams (docs/protocol.md "Discovery (SDDP)"): parse, filter and map to a panel.

Pure: no I/O, no clock and no logging; every function takes the untrusted datagram and returns ``None``
instead of raising.
"""

import ipaddress
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Final, final

MAX_DATAGRAM: Final = 512
"""Longest datagram read; longer ones are dropped, as the panel drops them."""
DEFAULT_MAX_AGE: Final = 90
"""``Max-Age`` in seconds when a datagram carries none (the reference sample's value)."""
MAX_AGE_CAP: Final = 1800
"""Longest ``Max-Age`` honoured, in seconds."""
MAX_PANELS: Final = 64
"""Most panels tracked at once."""

NOTIFY_ALIVE: Final = "NOTIFY ALIVE SDDP/1.0"
"""Start line of an advertisement."""
SEARCH_OK: Final = "SDDP/1.0 200 OK"
"""Start line of a search reply."""
_START_LINES: Final = frozenset({NOTIFY_ALIVE, SEARCH_OK})
_TYPE_PREFIX: Final = "dmp:security"
_MAC_DIGITS: Final = 12
_HEX: Final = frozenset("0123456789abcdef")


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
    """A DMP panel found over SDDP; hashable, and equal when ``host``, ``mac``, ``model`` and ``sddp_type`` are.

    ``max_age`` and ``last_seen`` are left out of equality and hashing, as the listener leaves them out of
    ``CHANGED``: a re-announcement with a new ``Max-Age`` is the same panel, refreshed.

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
    max_age: int = field(compare=False)
    last_seen: float = field(compare=False)

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a discovery carries no secret.

        Returns:
            The fields.
        """
        del include_secrets
        return {
            "host": self.host,
            "mac": self.mac,
            "model": self.model,
            "sddp_type": self.sddp_type,
            "max_age": self.max_age,
            "last_seen": self.last_seen,
        }


class ChangeKind(StrEnum):
    """What happened to a panel an :class:`~pydmp.discovery.SddpListener` tracks."""

    JOINED = "joined"
    """First announcement of its MAC."""
    CHANGED = "changed"
    """A known MAC announced a different host, model or type."""
    EXPIRED = "expired"
    """No announcement within ``Max-Age`` (the panel never announces that it leaves)."""


@final
@dataclass(frozen=True, slots=True)
class DiscoveryChange:
    """One change of the tracked panels.

    Attributes:
        kind: What happened.
        panel: The panel as announced (for ``EXPIRED``, as last announced).
    """

    kind: ChangeKind
    panel: DiscoveredPanel


class PanelTable:
    """The panels announced so far, by MAC, with their ``Max-Age`` deadlines; pure (times are passed in).

    Bounded for untrusted senders: at most :data:`MAX_PANELS` entries, and no deadline later than
    ``last_seen + MAX_AGE_CAP``.

    Attributes:
        ignored: Announcements of new MACs ignored because the table held :data:`MAX_PANELS`.
    """

    def __init__(self) -> None:
        """Create an empty table."""
        self._panels: dict[str, DiscoveredPanel] = {}
        self.ignored = 0

    @property
    def panels(self) -> Mapping[str, DiscoveredPanel]:
        """The tracked panels by MAC (a read-only live view)."""
        return MappingProxyType(self._panels)

    def __len__(self) -> int:
        """Return the number of tracked panels."""
        return len(self._panels)

    def observe(self, panel: DiscoveredPanel) -> DiscoveryChange | None:
        """Record an announcement.

        Args:
            panel: The announced panel.

        Returns:
            ``JOINED`` for a new MAC, ``CHANGED`` when a known MAC's host, model or type differs, else ``None``
            (a refresh: the stored ``last_seen`` and ``max_age`` move, or a new MAC ignored while the table holds
            :data:`MAX_PANELS`).
        """
        known = self._panels.get(panel.mac)
        if known is None and len(self._panels) >= MAX_PANELS:
            self.ignored += 1
            return None
        self._panels[panel.mac] = panel
        if known is None:
            return DiscoveryChange(ChangeKind.JOINED, panel)
        same = (known.host, known.model, known.sddp_type) == (panel.host, panel.model, panel.sddp_type)
        return None if same else DiscoveryChange(ChangeKind.CHANGED, panel)

    def expire(self, now: float) -> list[DiscoveryChange]:
        """Remove every panel whose deadline is at or before ``now``.

        Args:
            now: The current time on the clock ``last_seen`` uses.

        Returns:
            One ``EXPIRED`` change per removed panel.
        """
        gone = [panel for panel in self._panels.values() if _deadline(panel) <= now]
        for panel in gone:
            del self._panels[panel.mac]
        return [DiscoveryChange(ChangeKind.EXPIRED, panel) for panel in gone]

    def next_deadline(self) -> float | None:
        """Return the earliest deadline, or ``None`` when the table is empty."""
        return min(map(_deadline, self._panels.values()), default=None)


def _deadline(panel: DiscoveredPanel) -> float:
    return panel.last_seen + min(panel.max_age, MAX_AGE_CAP)


def parse_sddp(datagram: bytes) -> SddpMessage | None:
    """Parse one SDDP datagram: CRLF or LF line ends, any header-name case, quoted or bare values.

    Args:
        datagram: The untrusted datagram.

    Returns:
        The message, or ``None`` for anything that is not a well-formed ``NOTIFY ALIVE`` or ``200 OK``
        (over :data:`MAX_DATAGRAM` bytes, not ASCII, another start line, or a header line without ``:``).
    """
    if len(datagram) > MAX_DATAGRAM:
        return None
    try:
        text = datagram.decode("ascii")
    except UnicodeDecodeError:
        return None
    start, *lines = (line.removesuffix("\r") for line in text.split("\n"))
    if start not in _START_LINES:
        return None
    headers = _headers(lines)
    return None if headers is None else SddpMessage(start_line=start, headers=headers)


def _headers(lines: list[str]) -> dict[str, str] | None:
    """Collect ``Name: value`` lines (blank lines skipped); ``None`` when one has no colon."""
    headers: dict[str, str] = {}
    for line in filter(None, lines):
        name, colon, value = line.partition(":")
        if not colon:
            return None
        value = value.strip()
        quoted = len(value) > 1 and value[0] == value[-1] == '"'
        headers.setdefault(name.strip().lower(), value[1:-1] if quoted else value)
    return headers


def panel_from_message(msg: SddpMessage, *, source: str, seen_at: float) -> DiscoveredPanel | None:
    """Map a parsed message to the DMP panel it announces.

    The model and MAC come from ``Host`` (``<prefix>-<12 hex MAC>``), never from ``Type`` (which model a
    ``Type`` names is **[bench]**). ``host`` is ``source``: a ``From`` header must agree with it.

    Args:
        msg: The parsed message.
        source: The IP address the datagram came from.
        seen_at: When it arrived (monotonic seconds).

    Returns:
        The panel, or ``None`` when the message is not a DMP security panel's, its ``Type`` holds a control
        character, its ``Host`` is malformed, or its ``From`` disagrees with ``source``.
    """
    headers = msg.headers
    sddp_type = headers.get("type", "")
    kind = sddp_type.lower()
    if headers.get("manufacturer", "").upper() != "DMP" or not (
        kind == _TYPE_PREFIX or kind.startswith(_TYPE_PREFIX + ":")
    ):
        return None
    if not sddp_type.isprintable():  # shown to users verbatim: no escape or other control byte
        return None
    host = _split_host(headers.get("host", ""))
    if host is None or not _from_matches(headers.get("from"), source):
        return None
    model, mac = host
    return DiscoveredPanel(
        host=source,
        mac=mac,
        model=model,
        sddp_type=sddp_type,
        max_age=_max_age(headers.get("max-age")),
        last_seen=seen_at,
    )


def _split_host(value: str) -> tuple[str, str] | None:
    """Split ``xr150-<12 hex>`` into the upper-cased model and the lower-cased MAC."""
    prefix, dash, mac = value.rpartition("-")
    mac = mac.lower()
    if not dash or not prefix.isalnum() or len(mac) != _MAC_DIGITS or not set(mac) <= _HEX:
        return None
    return prefix.upper(), mac


def _from_matches(value: str | None, source: str) -> bool:
    """Whether ``From`` (``<ip>:1902``) is absent or names ``source``."""
    if value is None:
        return True
    address = value.rpartition(":")[0] or value
    try:
        return ipaddress.ip_address(address) == ipaddress.ip_address(source)
    except ValueError:
        return False


def _max_age(value: str | None) -> int:
    """``Max-Age`` clamped to ``1..MAX_AGE_CAP``; :data:`DEFAULT_MAX_AGE` when absent or not a number."""
    if value is None or not value.isdecimal():
        return DEFAULT_MAX_AGE
    return min(max(int(value), 1), MAX_AGE_CAP)


def build_search(tran: str) -> bytes:
    """Build the ``SEARCH dmp:security SDDP/1.0`` datagram carrying ``Tran: <tran>``.

    The target ``dmp:security`` matches every DMP panel's ``Type`` by prefix; CRLF line ends, nothing after
    the ``Tran`` line.

    Args:
        tran: The transaction id the panel echoes (digits).

    Returns:
        The datagram.
    """
    return f"SEARCH {_TYPE_PREFIX} SDDP/1.0\r\nTran: {tran}\r\n".encode("ascii")
