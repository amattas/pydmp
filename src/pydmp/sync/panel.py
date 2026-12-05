"""``DMPPanelSync``: the blocking face of :class:`~pydmp.panel.DMPPanel`, one line per member."""

import concurrent.futures
import logging
import weakref
from collections.abc import Awaitable, Callable
from typing import Self, final

from .._compat import deprecated
from ..exceptions import DMPConnectionError
from ..panel import DMPPanel
from ..panel.events import EventCallback, EventSource
from ..panel.status import update_status_body
from ..session.transport import DEFAULT_PORT
from ._adapter import _sync, _sync_property
from ._legacy import AreaSync, OutputSync, ZoneSync, _EntityShim, _shim_list, _shim_one
from ._runner import LoopThread

_LOGGER = logging.getLogger(__name__)


async def _build(port: int, reply_timeout: float) -> DMPPanel:
    return DMPPanel(port, reply_timeout)


async def _on_loop(method: Callable[[EventSource], None], server: EventSource) -> None:
    method(server)


def _log_failure(future: concurrent.futures.Future[None]) -> None:
    """Log a status-event handler that failed on the panel loop (exception type only)."""
    if not future.cancelled() and (error := future.exception()) is not None:
        _LOGGER.warning("Status event handler failed on the sync panel loop: %s", type(error).__name__)


async def _deliver[M](cb: Callable[[M], Awaitable[None]], msg: M) -> None:
    await cb(msg)


def _hop[M](cb: Callable[[M], Awaitable[None]], runner: LoopThread) -> Callable[[M], Awaitable[None]]:
    """A callback for the listener's loop that runs ``cb`` on the panel loop and returns at once."""

    async def hop(msg: M) -> None:
        try:
            future = runner.submit(_deliver(cb, msg))
        except DMPConnectionError as error:
            _LOGGER.warning("Status event dropped: %s", type(error).__name__)
            return
        future.add_done_callback(_log_failure)

    return hop


@final
class _LoopHopServer:
    """A listener on another loop, presented to the panel so its callbacks run on the panel's loop."""

    def __init__(self, server: EventSource, runner: LoopThread) -> None:
        self._server, self._runner = server, runner
        self._hops: dict[EventCallback, EventCallback] = {}

    def register_callback(self, cb: EventCallback) -> None:
        """Register a hop on the real listener that submits ``cb`` to the panel loop without waiting."""
        hop = _hop(cb, self._runner)
        self._hops[cb] = hop
        self._server.register_callback(hop)

    def remove_callback(self, cb: EventCallback) -> None:
        """Remove the hop registered for ``cb``."""
        if (hop := self._hops.pop(cb, None)) is not None:
            self._server.remove_callback(hop)


@final
class DMPPanelSync:
    """High-level synchronous interface to a DMP panel.

    Every method runs the :class:`~pydmp.panel.DMPPanel` coroutine of the same name on a private event
    loop hosted by a daemon thread, so it also works inside a running event loop, and background work
    (``start_keepalive``) keeps running between calls. Callbacks you pass (``on_disconnect``) run on that
    thread: calling a blocking method of this object from one raises ``RuntimeError`` instead of
    deadlocking. Call :meth:`close` (or use ``with``) to stop the thread.
    """

    _runner: LoopThread
    _target: DMPPanel

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0) -> None:
        """Start the loop thread and create the panel on it.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
        """
        self._runner = LoopThread()
        self._target = self._runner.run(_build(port, timeout))
        self._shims: dict[int, _EntityShim] = {}
        self._listeners: dict[EventSource, _LoopHopServer] = {}
        weakref.finalize(self, self._runner.close)

    connect = _sync(DMPPanel.connect)
    disconnect = _sync(DMPPanel.disconnect)
    is_connected = _sync_property(DMPPanel.is_connected)
    start_keepalive = _sync(DMPPanel.start_keepalive)
    stop_keepalive = _sync(DMPPanel.stop_keepalive)
    refresh = _sync(DMPPanel.refresh)
    # Read without a loop hop: the registry is copy-on-write, so a view taken here never changes size.
    areas = _sync_property(DMPPanel.areas)
    zones = _sync_property(DMPPanel.zones)
    outputs = _sync_property(DMPPanel.outputs)
    # 2.x keeps the 1.x return types (deprecated shims, one per number); 3.0 makes these plain _sync lines.
    get_areas = _shim_list(DMPPanel.get_areas, AreaSync)
    get_area = _shim_one(DMPPanel.get_area, AreaSync)
    get_zones = _shim_list(DMPPanel.get_zones, ZoneSync)
    get_zone = _shim_one(DMPPanel.get_zone, ZoneSync)
    get_outputs = _shim_list(DMPPanel.get_outputs, OutputSync)
    get_output = _shim_one(DMPPanel.get_output, OutputSync)
    arm_areas = _sync(DMPPanel.arm_areas)
    disarm_areas = _sync(DMPPanel.disarm_areas)
    bypass_zone = _sync(DMPPanel.bypass_zone)
    restore_zone = _sync(DMPPanel.restore_zone)
    set_output = _sync(DMPPanel.set_output)
    silence_alarm = _sync(DMPPanel.silence_alarm)
    sensor_reset = _sync(DMPPanel.sensor_reset)
    get_user_codes = _sync(DMPPanel.get_user_codes)
    get_user_profiles = _sync(DMPPanel.get_user_profiles)
    check_code = _sync(DMPPanel.check_code)

    @deprecated("DMPPanelSync.refresh() (also reads outputs)")
    def update_status(self) -> None:
        """Update every area and zone from the panel (``?WA`` + ``?WB``, the 1.x scope; no ``?WQ``).

        Returns ``None``; :meth:`refresh` also reads outputs.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page (``--`` or a ``-`` token).
            DMPInvalidResponseError: If a reply cannot be decoded or answers another command.
        """
        self._runner.run(update_status_body(self._target))

    def attach_status_server(self, server: EventSource) -> None:
        """Attach a DMPStatusServer to auto-refresh the user cache on Zu events.

        The listener may run on any loop or thread: its callbacks hop to this facade's loop, so the
        refresh runs where the panel lives. Attaching the same listener twice is a no-op.

        Args:
            server: The listener.

        Raises:
            DMPConnectionError: If the facade is closed.
        """
        hop = self._listeners.setdefault(server, _LoopHopServer(server, self._runner))
        self._runner.run(_on_loop(self._target.attach_status_server, hop))

    def detach_status_server(self, server: EventSource) -> None:
        """Detach a previously attached listener (unknown listeners are ignored).

        Args:
            server: The listener.

        Raises:
            DMPConnectionError: If the facade is closed.
        """
        if (hop := self._listeners.pop(server, None)) is not None:
            self._runner.run(_on_loop(self._target.detach_status_server, hop))

    def close(self) -> None:
        """Stop the loop thread (idempotent); later calls raise ``DMPConnectionError``.

        Pending background work (keep-alive) is cancelled; it does not log out (call :meth:`disconnect`
        first, or use ``with``).
        """
        self._runner.close()

    def __enter__(self) -> Self:
        """Context manager entry (the panel is not connected by it).

        Returns:
            This facade.
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """Disconnect, then stop the loop thread."""
        if self._runner.closed:
            return
        try:
            self.disconnect()
        finally:
            self.close()

    def __repr__(self) -> str:
        """String representation."""
        return f"<DMPPanelSync {self._target!r}>"
