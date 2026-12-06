"""SDDP discovery on the network (docs/protocol.md "Discovery (SDDP)"): active ``SEARCH``, passive listener.

Datagrams are untrusted: they are never logged, only their sender, length and why one was dropped.
"""

import asyncio
import contextlib
import ipaddress
import logging
import secrets
import socket
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Final, Self, final, override

from ..exceptions import DMPDiscoveryError
from ..session.keepalive import Clock, MonotonicClock
from .sddp import (
    MAX_PANELS,
    NOTIFY_ALIVE,
    SDDP_GROUP,
    SDDP_PORT,
    SEARCH_OK,
    DiscoveredPanel,
    DiscoveryChange,
    PanelTable,
    build_search,
    panel_from_message,
    parse_sddp,
)

_LOGGER = logging.getLogger(__name__)

MULTICAST_TTL: Final = 32
"""Multicast TTL of a ``SEARCH``, the panel's own."""
_ANY: Final = "0.0.0.0"  # noqa: S104 - the wildcard compared against, not bound here  # nosec B104
_RECEIVE_QUEUE: Final = 256
_CHANGE_QUEUE: Final = 256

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
    """Create a UDP socket and run each named setup step on it; a failing step raises ``DMPDiscoveryError``.

    ``OverflowError`` is a step failure too: ``bind`` raises it for a port outside ``0..65535``.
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


def _open_listen_socket(bind: str, port: int, group: str | None) -> socket.socket:
    if group is None:
        return _open_socket("SDDP listener", [(f"bind {bind}:{port}", lambda s: s.bind((bind, port)))])
    steps: list[_Step] = [("SO_REUSEADDR", lambda s: s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1))]
    if hasattr(socket, "SO_REUSEPORT"):  # shares 1902 with a Control4 controller or a second listener
        steps.append(("SO_REUSEPORT", lambda s: s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)))
    steps.append((f"bind port {port}", lambda s: s.bind(("", port))))
    join: _Step = (
        f"IP_ADD_MEMBERSHIP {group} on {bind}",
        lambda s: s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, _mreq(group, bind)),
    )
    steps.append(join)
    return _open_socket("SDDP listener", steps)


def _mreq(group: str, interface: str) -> bytes:
    """``struct ip_mreq``: the group, then the interface address (``OSError`` for a malformed one)."""
    return socket.inet_aton(group) + socket.inet_aton(interface)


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
    source address, which a host on the LAN can forge; a MAC that answers from two addresses is left out of
    the result (logged as a warning) rather than taking either.

    Args:
        timeout: Seconds to collect replies.
        bind: Local IPv4 address to send from; also the multicast interface unless it is ``0.0.0.0``.
        target: Where the search goes, an IPv4 address and a port ``1..65535``: the SDDP group, or one panel's
            address (whether a panel answers a unicast ``SEARCH`` is **[bench]**). A host name is refused: it
            would be resolved by a blocking lookup on the event loop.

    Returns:
        The panels found (one per MAC, at most ``MAX_PANELS``), sorted by MAC; ``[]`` when nothing answers.

    Raises:
        DMPDiscoveryError: If ``target`` is not an IPv4 address and port, the socket cannot be created,
            configured or bound, or the search cannot be sent.
    """
    _check_target(target)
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


def _check_target(target: tuple[str, int]) -> None:
    """Refuse a ``target`` that is not an IPv4 address and a port ``1..65535``, before any socket exists."""
    host, port = target
    try:
        ipaddress.IPv4Address(host)
    except ValueError as exc:
        raise DMPDiscoveryError(f"SDDP search: target {host!r} is not an IPv4 address") from exc
    if not 0 < port < 65536:  # noqa: PLR2004 - the UDP port range
        raise DMPDiscoveryError(f"SDDP search: target port {port} is not in 1-65535")


async def _collect(queue: asyncio.Queue[_Datagram], tran: str, seconds: float) -> list[DiscoveredPanel]:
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


@final
class SddpListener:
    """Track DMP panels from their ``NOTIFY ALIVE`` announcements; iterate the changes.

    Use as ``async with SddpListener() as listener: async for change in listener: ...``. A panel joins on its
    first announcement and expires ``Max-Age`` seconds after its last one (the panel never announces that it
    leaves); a known MAC that announces a different host, model or type is ``CHANGED``. SDDP is
    unauthenticated: a ``CHANGED`` host is a claim any host that can reach UDP port 1902 here can make (the
    socket is bound to every local address, so that includes routed hosts), so confirm it before sending a
    panel's remote key to the new address.

    Changes wait in a queue of 256; when it is full the oldest is dropped (logged once). Each ``async with``
    block starts with no panels and no pending change; the listener cannot be entered twice at once. There is
    no sync counterpart: use :func:`~pydmp.discover_sync` from blocking code.
    """

    def __init__(
        self,
        *,
        bind: str = "0.0.0.0",  # noqa: S104 - a listener must hear every interface by default  # nosec B104
        port: int = SDDP_PORT,
        group: str | None = SDDP_GROUP,
        clock: Clock | None = None,
    ) -> None:
        """Create a closed listener.

        Args:
            bind: Interface address that joins ``group``; with ``group=None``, the address bound.
            port: UDP port (``0`` picks a free one, for tests).
            group: Multicast group joined, or ``None`` to join nothing and bind ``(bind, port)``.
            clock: Time source for ``last_seen`` and expiry; default :class:`~pydmp.MonotonicClock`.
        """
        self._bind, self._port, self._group = bind, port, group
        self._clock: Clock = clock or MonotonicClock()
        self._table = PanelTable()
        self._changes: asyncio.Queue[DiscoveryChange | None] = asyncio.Queue(_CHANGE_QUEUE)
        self._transport: asyncio.DatagramTransport | None = None
        self._task: asyncio.Task[None] | None = None
        self._overflowed = False
        self._table_full_logged = False

    @property
    def address(self) -> tuple[str, int]:
        """The bound address, valid inside the ``async with`` block.

        Raises:
            RuntimeError: Outside the ``async with`` block.
        """
        if self._transport is None:
            raise RuntimeError("SddpListener is not open")
        host, port = self._transport.get_extra_info("sockname")
        return str(host), int(port)

    @property
    def panels(self) -> Mapping[str, DiscoveredPanel]:
        """The panels tracked now, by MAC (a read-only live view)."""
        return self._table.panels

    async def __aenter__(self) -> Self:
        """Open the socket (join the group) and start tracking afresh: no panel or change of an earlier block.

        Returns:
            This listener.

        Raises:
            RuntimeError: If the listener is already open.
            DMPDiscoveryError: If the socket cannot be created, bound or joined to the group.
        """
        if self._task is not None:
            raise RuntimeError("SddpListener is already open")
        self._table = PanelTable()
        self._changes = asyncio.Queue(_CHANGE_QUEUE)
        self._overflowed = self._table_full_logged = False
        transport, protocol = await _endpoint(_open_listen_socket(self._bind, self._port, self._group))
        self._transport = transport
        self._task = asyncio.create_task(self._run(protocol.queue), name="pydmp-sddp-listener")
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Stop tracking, close the socket and end the iteration (also when this exit is cancelled)."""
        task, self._task = self._task, None
        try:
            if task is not None:
                task.cancel()
                await asyncio.wait([task])
        finally:
            if self._transport is not None:
                self._transport.close()
                self._transport = None
            self._publish(None)

    def __aiter__(self) -> Self:
        """Return this listener.

        Returns:
            This listener.
        """
        return self

    async def __anext__(self) -> DiscoveryChange:
        """Wait for the next change.

        Returns:
            The change.

        Raises:
            StopAsyncIteration: Once the listener is closed (or was never opened).
        """
        if self._task is None:
            raise StopAsyncIteration
        change = await self._changes.get()
        if change is None:
            self._changes.put_nowait(None)  # every later call ends too
            raise StopAsyncIteration
        return change

    async def _run(self, datagrams: asyncio.Queue[_Datagram]) -> None:
        """Handle each datagram; expire on every wake, a datagram's or the next deadline's."""
        while True:
            datagram = await self._next_datagram(datagrams)
            if datagram is not None:
                self._receive(*datagram)
            for change in self._table.expire(self._clock.monotonic()):
                self._publish(change)

    async def _next_datagram(self, datagrams: asyncio.Queue[_Datagram]) -> _Datagram | None:
        """Return the next datagram, or ``None`` when the next expiry deadline comes first (no busy-wait)."""
        deadline = self._table.next_deadline()
        if deadline is None:
            return await datagrams.get()
        receive = asyncio.ensure_future(datagrams.get())
        sleep = asyncio.ensure_future(self._clock.sleep(max(0.0, deadline - self._clock.monotonic())))
        try:
            await asyncio.wait((receive, sleep), return_when=asyncio.FIRST_COMPLETED)
        finally:
            receive.cancel()
            sleep.cancel()
        return receive.result() if receive.done() and not receive.cancelled() else None

    def _receive(self, data: bytes, source: str) -> None:
        msg = parse_sddp(data)
        panel = None
        if msg is not None and msg.start_line == NOTIFY_ALIVE:
            panel = panel_from_message(msg, source=source, seen_at=self._clock.monotonic())
        if panel is None:
            _LOGGER.debug("SDDP datagram from %s (%d bytes) dropped: not a DMP panel's announcement", source, len(data))
            return
        ignored = self._table.ignored
        change = self._table.observe(panel)
        if change is not None:
            self._publish(change)
        elif self._table.ignored > ignored and not self._table_full_logged:  # logged once per listener
            self._table_full_logged = True
            _LOGGER.warning("SDDP panel table full (%d): ignoring announcements of new MACs", MAX_PANELS)

    def _publish(self, change: DiscoveryChange | None) -> None:
        if change is not None:
            _LOGGER.debug("SDDP panel %s %s at %s", change.panel.mac, change.kind, change.panel.host)
        if self._changes.full():
            self._changes.get_nowait()
            if not self._overflowed:
                self._overflowed = True
                _LOGGER.warning("SDDP change queue full: dropping the oldest changes")
        self._changes.put_nowait(change)
