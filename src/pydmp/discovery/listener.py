"""SDDP passive discovery (docs/protocol.md "Discovery (SDDP)"): track panels from ``NOTIFY ALIVE``.

Datagrams are untrusted: they are never logged, only their sender, length and why one was dropped.
"""

import asyncio
import logging
import socket
import sys
from collections.abc import Mapping
from typing import Final, Self, final

from ..const.sddp import ALL_INTERFACES, SDDP_GROUP, SDDP_PORT
from ..session.keepalive import Clock, MonotonicClock
from ._udp import Datagram, Step, endpoint, ipv4, open_socket
from .sddp import (
    MAX_PANELS,
    NOTIFY_ALIVE,
    DiscoveredPanel,
    DiscoveryChange,
    PanelTable,
    panel_from_message,
    parse_sddp,
)

_LOGGER = logging.getLogger(__name__)

_CHANGE_QUEUE: Final = 256
_IP_MULTICAST_ALL: Final = 49
"""Linux ``IP_MULTICAST_ALL`` (``<linux/in.h>``), which Python's ``socket`` does not export."""


def _open_listen_socket(bind: str, port: int, group: str | None) -> socket.socket:
    # Checked before any socket call: a host name is refused, never resolved by a blocking lookup.
    ipv4("SDDP listener", "bind", bind)
    if group is None:
        return open_socket("SDDP listener", [(f"bind {bind}:{port}", lambda s: s.bind((bind, port)))])
    ipv4("SDDP listener", "group", group)
    steps: list[Step] = [("SO_REUSEADDR", lambda s: s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1))]
    if hasattr(socket, "SO_REUSEPORT"):  # shares 1902 with a Control4 controller or a second listener
        steps.append(("SO_REUSEPORT", lambda s: s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)))
    # Bound to the group, the socket hears only datagrams sent to it (no unicast from a routed host); Windows
    # cannot bind a multicast address, so it keeps the wildcard.
    address = "" if sys.platform == "win32" else group
    # Linux also delivers the group as joined by any other socket on the host, on any interface, unless
    # IP_MULTICAST_ALL is off: then the socket hears only its own join, on ``bind``.
    if sys.platform == "linux":
        off: Step = ("IP_MULTICAST_ALL off", lambda s: s.setsockopt(socket.IPPROTO_IP, _IP_MULTICAST_ALL, 0))
        steps.append(off)
    steps.append((f"bind {address or '*'}:{port}", lambda s: s.bind((address, port))))
    join: Step = (
        f"IP_ADD_MEMBERSHIP {group} on {bind}",
        lambda s: s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, _mreq(group, bind)),
    )
    steps.append(join)
    return open_socket("SDDP listener", steps)


def _mreq(group: str, interface: str) -> bytes:
    """``struct ip_mreq``: the group, then the interface address (both already checked by ``ipv4``)."""
    return socket.inet_aton(group) + socket.inet_aton(interface)


@final
class SddpListener:
    """Track DMP panels from their ``NOTIFY ALIVE`` announcements; iterate the changes.

    Use as ``async with SddpListener() as listener: async for change in listener: ...``. A panel joins on its
    first announcement and expires ``Max-Age`` seconds after its last one (the panel never announces that it
    leaves); a known MAC that announces a different host, model or type is ``CHANGED``. The socket is bound
    to the group, so it hears only datagrams sent to the group (on Windows, which cannot bind a multicast
    address, it is bound to every local address and also hears unicast to port 1902). SDDP is
    unauthenticated: a ``CHANGED`` host is a claim any host on the segment can make, so confirm it before
    sending a panel's remote key to the new address.

    Changes wait in a queue of 256; when it is full the oldest is dropped (logged once). Each ``async with``
    block starts with no panels and no pending change; the listener cannot be entered twice at once. If
    tracking fails, the error is logged and the iteration ends. There is no sync counterpart: use
    :func:`~pydmp.discover_sync` from blocking code.
    """

    def __init__(
        self,
        *,
        bind: str = ALL_INTERFACES,
        port: int = SDDP_PORT,
        group: str | None = SDDP_GROUP,
        clock: Clock | None = None,
    ) -> None:
        """Create a closed listener.

        Args:
            bind: IPv4 address of the interface that joins ``group``; with ``group=None``, the address bound.
                A host name is refused on entry.
            port: UDP port (``0`` picks a free one, for tests).
            group: Multicast group joined (an IPv4 address, checked on entry), or ``None`` to join nothing and
                bind ``(bind, port)``.
            clock: Time source for ``last_seen`` and expiry; default :class:`~pydmp.MonotonicClock`.
        """
        self._bind, self._port, self._group = bind, port, group
        self._clock: Clock = clock or MonotonicClock()
        self._table = PanelTable()
        self._changes: asyncio.Queue[DiscoveryChange | None] = asyncio.Queue(_CHANGE_QUEUE)
        self._transport: asyncio.DatagramTransport | None = None
        self._task: asyncio.Task[None] | None = None
        self._entered = False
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
            RuntimeError: If the listener is already open (or being opened).
            DMPDiscoveryError: If ``bind`` or ``group`` is not an IPv4 address, or the socket cannot be
                created, bound or joined to the group.
        """
        if self._entered:
            raise RuntimeError("SddpListener is already open")
        self._entered = True  # claimed before the first await: a concurrent entry raises above
        self._table = PanelTable()
        self._changes = asyncio.Queue(_CHANGE_QUEUE)
        self._overflowed = self._table_full_logged = False
        try:
            transport, protocol = await endpoint(_open_listen_socket(self._bind, self._port, self._group))
        except BaseException:
            self._entered = False
            raise
        self._transport = transport
        self._task = asyncio.create_task(self._run(protocol.queue), name="pydmp-sddp-listener")
        self._task.add_done_callback(self._tracking_ended)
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
            self._entered = False
            self._publish(None)

    def _tracking_ended(self, task: asyncio.Task[None]) -> None:
        """End the iteration when the tracking task fails, logging why (a cancel is ``__aexit__``'s own)."""
        if task.cancelled():
            return
        _LOGGER.error("SDDP listener stopped: tracking failed", exc_info=task.exception())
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
        queue = self._changes  # this session's: a re-entry while waiting replaces the attribute
        change = await queue.get()
        if change is None:
            queue.put_nowait(None)  # every later call on this session ends too
            raise StopAsyncIteration
        return change

    async def _run(self, datagrams: asyncio.Queue[Datagram]) -> None:
        """Handle each datagram; expire on every wake, a datagram's or the next deadline's."""
        while True:
            datagram = await self._next_datagram(datagrams)
            if datagram is not None:
                self._receive(*datagram)
            for change in self._table.expire(self._clock.monotonic()):
                self._publish(change)

    async def _next_datagram(self, datagrams: asyncio.Queue[Datagram]) -> Datagram | None:
        """Return the next datagram, or ``None`` when the next expiry deadline comes first (no busy-wait)."""
        deadline = self._table.next_deadline()
        if deadline is None:
            return await datagrams.get()
        sleep = asyncio.ensure_future(self._clock.sleep(max(0.0, deadline - self._clock.monotonic())))
        receive = asyncio.ensure_future(datagrams.get())
        try:
            await asyncio.wait((receive, sleep), return_when=asyncio.FIRST_COMPLETED)
        finally:
            receive.cancel()
            sleep.cancel()
        if sleep.done() and not sleep.cancelled():
            sleep.result()  # a failing clock ends the tracking task instead of a busy loop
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
