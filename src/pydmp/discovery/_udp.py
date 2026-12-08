"""UDP plumbing shared by the SDDP search and listener: socket setup steps and a datagram queue.

Datagrams are untrusted: they are never logged, only their sender.
"""

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Callable, Sequence
from typing import Final, final, override

from ..exceptions import DMPDiscoveryError

_LOGGER = logging.getLogger(__name__)

_RECEIVE_QUEUE: Final = 256

type Step = tuple[str, Callable[[socket.socket], object]]
"""A named socket setup step; the name goes into the ``DMPDiscoveryError`` when it fails."""
type Datagram = tuple[bytes, str]
"""A datagram and its sender's IP address."""


@final
class DatagramQueue(asyncio.DatagramProtocol):
    """Queue each datagram with its sender's IP; a full queue drops the newest."""

    def __init__(self) -> None:
        """Create an empty queue of 256 datagrams."""
        self.queue: asyncio.Queue[Datagram] = asyncio.Queue(_RECEIVE_QUEUE)

    @override
    def datagram_received(self, data: bytes, addr: tuple[object, int]) -> None:
        try:
            self.queue.put_nowait((data, str(addr[0])))
        except asyncio.QueueFull:
            _LOGGER.debug("SDDP datagram from %s dropped: receive queue full", addr[0])

    @override
    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("SDDP socket error ignored: %s", exc)


def ipv4(what: str, role: str, address: str) -> str:
    """Return ``address`` if it is a dotted-quad IPv4 address, checked with no name lookup.

    Strict, unlike ``socket.inet_aton`` (which takes ``127.1`` and ignores text after a space): an address that
    fails here never reaches ``bind()``, whose resolver lookup would block the event loop.

    Args:
        what: The caller, for the error message (``SDDP search``, ``SDDP listener``).
        role: The argument, for the error message (``bind``, ``group``, ``target``).
        address: The caller-supplied address.

    Returns:
        ``address`` unchanged.

    Raises:
        DMPDiscoveryError: If ``address`` is not an IPv4 address.
    """
    try:
        ipaddress.IPv4Address(address)
    except ValueError as exc:
        raise DMPDiscoveryError(f"{what}: {role} {address!r} is not an IPv4 address") from exc
    return address


def open_socket(what: str, steps: Sequence[Step]) -> socket.socket:
    """Create a UDP socket and run each named setup step on it.

    ``OverflowError`` is a step failure too: ``bind`` raises it for a port outside ``0..65535``.

    Args:
        what: The caller, for the error message (``SDDP search``, ``SDDP listener``).
        steps: The setup steps, run in order.

    Returns:
        The configured socket.

    Raises:
        DMPDiscoveryError: If the socket cannot be created or a step fails (the socket is then closed).
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError as exc:
        raise DMPDiscoveryError(f"{what}: cannot create a UDP socket: {exc}") from exc
    for name, step in steps:
        try:
            step(sock)
        except (OSError, OverflowError) as exc:
            sock.close()
            raise DMPDiscoveryError(f"{what}: {name} failed: {exc}") from exc
    return sock


async def endpoint(sock: socket.socket) -> tuple[asyncio.DatagramTransport, DatagramQueue]:
    """Hand ``sock`` to the running loop (closing it if that fails).

    Args:
        sock: A configured UDP socket.

    Returns:
        The transport and the protocol whose ``queue`` receives the datagrams.
    """
    try:
        return await asyncio.get_running_loop().create_datagram_endpoint(DatagramQueue, sock=sock)
    except BaseException:
        sock.close()
        raise
