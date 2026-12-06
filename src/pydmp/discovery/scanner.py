"""SDDP active discovery (docs/protocol.md "Discovery (SDDP)"): send a ``SEARCH``, collect the replies.

Datagrams are untrusted: they are never logged, only their sender, length and why one was dropped.
"""

import asyncio
import contextlib
import ipaddress
import logging
import math
import secrets
import socket
import time
from typing import Final

from ..const.sddp import ALL_INTERFACES, SDDP_GROUP, SDDP_PORT
from ..exceptions import DMPDiscoveryError
from ._udp import Datagram, Step, endpoint, open_socket
from .sddp import (
    SEARCH_OK,
    DiscoveredPanel,
    PanelTable,
    build_search,
    panel_from_message,
    parse_sddp,
)

_LOGGER = logging.getLogger(__name__)

MULTICAST_TTL: Final = 32
"""Multicast TTL of a ``SEARCH``, the panel's own."""


def _open_search_socket(bind: str) -> socket.socket:
    steps: list[Step] = [
        ("IP_MULTICAST_TTL", lambda s: s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, MULTICAST_TTL))
    ]
    if bind != ALL_INTERFACES:
        iface = (
            f"IP_MULTICAST_IF {bind}",
            lambda s: s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(bind)),
        )
        steps.append(iface)
    steps.append((f"bind {bind}", lambda s: s.bind((bind, 0))))
    return open_socket("SDDP search", steps)


async def discover(
    *,
    timeout: float = 3.0,  # noqa: ASYNC109 - the search duration is the API
    bind: str = ALL_INTERFACES,
    target: tuple[str, int] = (SDDP_GROUP, SDDP_PORT),
) -> list[DiscoveredPanel]:
    """Search for DMP panels: send one ``SEARCH`` and collect ``200 OK`` replies for ``timeout`` seconds.

    Replies are accepted from any source port (the panel answers from the requester's port number, not
    1902) and only when they echo this search's ``Tran``. SDDP is unauthenticated: ``host`` is the reply's
    source address, which a host on the LAN can forge; a MAC that answers from two addresses is left out of
    the result (logged as a warning) rather than taking either.

    Args:
        timeout: Seconds to collect replies, a finite number (NaN would never expire).
        bind: Local IPv4 address to send from; also the multicast interface unless it is ``0.0.0.0``.
        target: Where the search goes, an IPv4 address and a port ``1..65535``: the SDDP group, or one panel's
            address (whether a panel answers a unicast ``SEARCH`` is **[bench]**). A host name is refused: it
            would be resolved by a blocking lookup on the event loop.

    Returns:
        The panels found (one per MAC, at most ``MAX_PANELS``), sorted by MAC; ``[]`` when nothing answers.

    Raises:
        DMPDiscoveryError: If ``timeout`` is not finite, ``target`` is not an IPv4 address and port, the
            socket cannot be created, configured or bound, or the search cannot be sent.
    """
    if not math.isfinite(timeout):
        raise DMPDiscoveryError(f"SDDP search: timeout {timeout!r} is not a finite number")
    _check_target(target)

    tran = str(secrets.randbelow(10**9))
    sock = _open_search_socket(bind)
    try:
        sock.sendto(build_search(tran), target)
    except OSError as exc:
        sock.close()
        raise DMPDiscoveryError(f"SDDP search: sendto {target[0]}:{target[1]} failed: {exc}") from exc
    transport, protocol = await endpoint(sock)
    try:
        return await _collect(protocol.queue, tran, timeout)
    finally:
        transport.close()


def _check_target(target: tuple[str, int]) -> None:
    """Refuse a ``target`` that is not an IPv4 address and a port ``1..65535``, before any socket exists."""
    host, port = target
    try:
        ipaddress.IPv4Address(host)
    except ValueError as exc:
        raise DMPDiscoveryError(f"SDDP search: target {host!r} is not an IPv4 address") from exc
    if not 0 < port < 65536:  # noqa: PLR2004 - the UDP port range
        raise DMPDiscoveryError(f"SDDP search: target port {port} is not in 1-65535")


async def _collect(queue: asyncio.Queue[Datagram], tran: str, seconds: float) -> list[DiscoveredPanel]:
    found = PanelTable()  # one entry per MAC, at most MAX_PANELS; never expired here
    conflicted: set[str] = set()  # MACs answered from more than one address
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            while True:
                data, source = await queue.get()
                if (panel := _search_reply(data, source, tran)) is not None:
                    _observe_reply(found, conflicted, panel)
    return sorted((p for p in found.panels.values() if p.mac not in conflicted), key=lambda panel: panel.mac)


def _observe_reply(found: PanelTable, conflicted: set[str], panel: DiscoveredPanel) -> None:
    """Record a search reply; a MAC already found at another address joins ``conflicted`` (warned once)."""
    known = found.panels.get(panel.mac)
    if known is not None and known.host != panel.host and panel.mac not in conflicted:
        conflicted.add(panel.mac)
        _LOGGER.warning("SDDP search: MAC %s answered from %s and %s; left out", panel.mac, known.host, panel.host)
    found.observe(panel)


def _search_reply(data: bytes, source: str, tran: str) -> DiscoveredPanel | None:
    msg = parse_sddp(data)
    if msg is None or msg.start_line != SEARCH_OK:
        reason = "not a search reply"
    elif msg.headers.get("tran") != tran:
        reason = "Tran is not this search's"
    elif (panel := panel_from_message(msg, source=source, seen_at=time.monotonic())) is None:
        reason = "not a DMP panel, bad Host, or From disagrees with the sender"
    else:
        return panel
    _LOGGER.debug("SDDP datagram from %s (%d bytes) dropped: %s", source, len(data), reason)
    return None
