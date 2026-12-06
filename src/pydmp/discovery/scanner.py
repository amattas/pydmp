"""SDDP discovery on the network (docs/protocol.md "Discovery (SDDP)"): active ``SEARCH``.

Datagrams are untrusted: they are never logged, only their sender, length and why one was dropped.
"""

import asyncio
import contextlib
import logging
import secrets
import socket
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Final, Self, final, override

from ..exceptions import DMPDiscoveryError
from ..session.keepalive import Clock
from .sddp import (
    MAX_PANELS,
    SDDP_GROUP,
    SDDP_PORT,
    SEARCH_OK,
    DiscoveredPanel,
    DiscoveryChange,
    build_search,
    panel_from_message,
    parse_sddp,
)

_LOGGER = logging.getLogger(__name__)

MULTICAST_TTL: Final = 32
"""Multicast TTL of a ``SEARCH``, the panel's own."""
_ANY: Final = "0.0.0.0"  # noqa: S104 - the wildcard compared against, not bound here  # nosec B104
_RECEIVE_QUEUE: Final = 256

type _Step = tuple[str, Callable[[socket.socket], object]]
type _Datagram = tuple[bytes, str]


@final
class _DatagramQueue(asyncio.DatagramProtocol):
    """Queue each datagram with its sender's IP; a full queue drops the newest."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[_Datagram] = asyncio.Queue(_RECEIVE_QUEUE)

    @override
    def datagram_received(self, data: bytes, addr: tuple[object, int]) -> None:
        try:
            self.queue.put_nowait((data, str(addr[0])))
        except asyncio.QueueFull:
            _LOGGER.debug("SDDP datagram from %s dropped: receive queue full", addr[0])

    @override
    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("SDDP socket error ignored: %s", exc)


def _open_socket(what: str, steps: Sequence[_Step]) -> socket.socket:
    """Create a UDP socket and run each named setup step on it, mapping ``OSError`` to ``DMPDiscoveryError``."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError as exc:
        raise DMPDiscoveryError(f"{what}: cannot create a UDP socket: {exc}") from exc
    for name, step in steps:
        try:
            step(sock)
        except OSError as exc:
            sock.close()
            raise DMPDiscoveryError(f"{what}: {name} failed: {exc}") from exc
    return sock


def _open_search_socket(bind: str) -> socket.socket:
    steps: list[_Step] = [
        ("IP_MULTICAST_TTL", lambda s: s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, MULTICAST_TTL))
    ]
    if bind != _ANY:
        iface = (
            f"IP_MULTICAST_IF {bind}",
            lambda s: s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(bind)),
        )
        steps.append(iface)
    steps.append((f"bind {bind}", lambda s: s.bind((bind, 0))))
    return _open_socket("SDDP search", steps)


async def _endpoint(sock: socket.socket) -> tuple[asyncio.DatagramTransport, _DatagramQueue]:
    """Hand ``sock`` to the running loop (closing it if that fails)."""
    try:
        return await asyncio.get_running_loop().create_datagram_endpoint(_DatagramQueue, sock=sock)
    except BaseException:
        sock.close()
        raise


async def discover(
    *,
    timeout: float = 3.0,  # noqa: ASYNC109 - the search duration is the API
    bind: str = "0.0.0.0",  # noqa: S104 - a search must reach every interface by default  # nosec B104
    target: tuple[str, int] = (SDDP_GROUP, SDDP_PORT),
) -> list[DiscoveredPanel]:
    """Search for DMP panels: send one ``SEARCH`` and collect ``200 OK`` replies for ``timeout`` seconds.

    Replies are accepted from any source port (the panel answers from the requester's port number, not
    1902) and only when they echo this search's ``Tran``. SDDP is unauthenticated: ``host`` is the reply's
    source address, which a host on the LAN can forge.

    Args:
        timeout: Seconds to collect replies.
        bind: Local IPv4 address to send from; also the multicast interface unless it is ``0.0.0.0``.
        target: Where the search goes: the SDDP group, or one panel's address (whether a panel answers a
            unicast ``SEARCH`` is **[bench]**).

    Returns:
        The panels found (one per MAC, the last reply wins, at most ``MAX_PANELS``), sorted by MAC; ``[]``
        when nothing answers.

    Raises:
        DMPDiscoveryError: If the socket cannot be created, configured or bound, or the search cannot be sent.
    """
    tran = str(secrets.randbelow(10**9))
    sock = _open_search_socket(bind)
    try:
        sock.sendto(build_search(tran), target)
    except OSError as exc:
        sock.close()
        raise DMPDiscoveryError(f"SDDP search: sendto {target[0]}:{target[1]} failed: {exc}") from exc
    transport, protocol = await _endpoint(sock)
    try:
        return await _collect(protocol.queue, tran, timeout)
    finally:
        transport.close()


async def _collect(queue: asyncio.Queue[_Datagram], tran: str, seconds: float) -> list[DiscoveredPanel]:
    found: dict[str, DiscoveredPanel] = {}
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            while True:
                data, source = await queue.get()
                panel = _search_reply(data, source, tran)
                if panel is not None and (panel.mac in found or len(found) < MAX_PANELS):
                    found[panel.mac] = panel
    return sorted(found.values(), key=lambda panel: panel.mac)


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


@final
class SddpListener:
    """Stub."""

    def __init__(
        self,
        *,
        bind: str = "0.0.0.0",  # noqa: S104 - a listener must hear every interface by default  # nosec B104
        port: int = SDDP_PORT,
        group: str | None = SDDP_GROUP,
        clock: Clock | None = None,
    ) -> None:
        """Stub."""
        self._bind, self._port, self._group, self._clock = bind, port, group, clock
        self._transport: asyncio.DatagramTransport | None = None

    @property
    def address(self) -> tuple[str, int]:
        """Stub."""
        if self._transport is None:
            raise RuntimeError("not open")
        host, port = self._transport.get_extra_info("sockname")
        return str(host), int(port)

    @property
    def panels(self) -> Mapping[str, DiscoveredPanel]:
        """Stub."""
        return {}

    async def __aenter__(self) -> Self:
        """Stub."""
        sock = _open_socket("SDDP listener", [(f"bind {self._bind}", lambda s: s.bind((self._bind, self._port)))])
        self._transport, _ = await _endpoint(sock)
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Stub."""
        if self._transport is not None:
            self._transport.close()

    def __aiter__(self) -> Self:
        """Stub."""
        return self

    async def __anext__(self) -> DiscoveryChange:
        """Stub."""
        raise StopAsyncIteration
