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


type _Callback[M] = Callable[[M], Awaitable[None]]


def _hop[M](cb: _Callback[M], runner: LoopThread, remove: Callable[[_Callback[M]], None]) -> _Callback[M]:
    """A callback for the listener's loop that runs ``cb`` on the panel loop and returns at once.

    Once the facade is closed it ``remove``s itself from the listener, so a hop registered while ``close()``
    ran on another thread cannot outlive the facade.
    """

    async def hop(msg: M) -> None:
        try:
            future = runner.submit(_deliver(cb, msg))
        except DMPConnectionError:
            remove(hop)
            _LOGGER.debug("Status listener detached from a closed sync panel")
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
        hop = _hop(cb, self._runner, self._server.remove_callback)
        self._hops[cb] = hop
        self._server.register_callback(hop)

    def remove_callback(self, cb: EventCallback) -> None:
        """Remove the hop registered for ``cb``."""
        if (hop := self._hops.pop(cb, None)) is not None:
            self._server.remove_callback(hop)

    def detach_all(self) -> None:
        """Remove every hop from the real listener, which may outlive the closed facade."""
        while self._hops:  # popitem: safe against a concurrent register or a second close()
            _, hop = self._hops.popitem()
            self._server.remove_callback(hop)


def _teardown(runner: LoopThread, panel: DMPPanel, listeners: dict[EventSource, _LoopHopServer]) -> None:
    """Disconnect (log out) as the loop stops, then detach every listener; never references the facade."""
    runner.close(release=panel.disconnect)
    while listeners:  # popitem: safe against a concurrent attach or a second close()
        _, hop_server = listeners.popitem()
        hop_server.detach_all()


@final
class _Owner:
    """The connection's owner, held by the facade and by every shim it returned; the last one dropped tears down.

    Acyclic (it never references the facade or a shim), so dropping the last holder finalizes it at once on the
    dropping thread, as in 1.x where a shim kept its panel alive.
    """

    __slots__ = ("__weakref__", "close", "listeners", "panel", "runner")

    def __init__(self, runner: LoopThread, panel: DMPPanel) -> None:
        self.runner, self.panel = runner, panel
        self.listeners: dict[EventSource, _LoopHopServer] = {}
        self.close = weakref.finalize(self, _teardown, runner, panel, self.listeners)


@final
class DMPPanelSync:
    """High-level synchronous interface to a DMP panel.

    Every method runs the :class:`~pydmp.panel.DMPPanel` coroutine of the same name on a private event
    loop hosted by a daemon thread, so it also works inside a running event loop, and background work
    (``start_keepalive``) keeps running between calls. Callbacks you pass (``on_disconnect``) run on that
    thread: calling a blocking method of this object from one raises ``RuntimeError`` instead of
    deadlocking. Call :meth:`close` (or use ``with``) to disconnect and stop the thread.
    """

    _runner: LoopThread
    _target: DMPPanel

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0) -> None:
        """Start the loop thread and create the panel on it.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
        """
        runner = LoopThread()
        self._owner = _Owner(runner, runner.run(_build(port, timeout)))
        self._runner, self._target, self._listeners = runner, self._owner.panel, self._owner.listeners
        self._shims: dict[int, _EntityShim] = {}

    connect = _sync(DMPPanel.connect)
    """Blocking `DMPPanel.connect` (same arguments, result and errors)."""
    disconnect = _sync(DMPPanel.disconnect)
    """Blocking `DMPPanel.disconnect` (same arguments, result and errors)."""
    is_connected = _sync_property(DMPPanel.is_connected)
    """`DMPPanel.is_connected` (a plain read on the calling thread; it works after close)."""
    start_keepalive = _sync(DMPPanel.start_keepalive)
    """Blocking `DMPPanel.start_keepalive` (same arguments, result and errors)."""
    stop_keepalive = _sync(DMPPanel.stop_keepalive)
    """Blocking `DMPPanel.stop_keepalive` (same arguments, result and errors)."""
    refresh = _sync(DMPPanel.refresh)
    """Blocking `DMPPanel.refresh` (same arguments, result and errors)."""
    # Read without a loop hop: the registry is copy-on-write, so a view taken here never changes size.
    areas = _sync_property(DMPPanel.areas)
    """`DMPPanel.areas` (a plain read on the calling thread)."""
    zones = _sync_property(DMPPanel.zones)
    """`DMPPanel.zones` (a plain read on the calling thread)."""
    outputs = _sync_property(DMPPanel.outputs)
    """`DMPPanel.outputs` (a plain read on the calling thread)."""
    # 2.x keeps the 1.x return types (deprecated shims, one per number); 3.0 makes these plain _sync lines.
    get_areas = _shim_list(DMPPanel.get_areas, AreaSync)
    """Blocking `DMPPanel.get_areas`; in 2.x returns deprecated `AreaSync` wrappers."""
    get_area = _shim_one(DMPPanel.get_area, AreaSync)
    """Blocking `DMPPanel.get_area`; in 2.x returns the deprecated `AreaSync` wrapper."""
    get_zones = _shim_list(DMPPanel.get_zones, ZoneSync)
    """Blocking `DMPPanel.get_zones`; in 2.x returns deprecated `ZoneSync` wrappers."""
    get_zone = _shim_one(DMPPanel.get_zone, ZoneSync)
    """Blocking `DMPPanel.get_zone`; in 2.x returns the deprecated `ZoneSync` wrapper."""
    get_outputs = _shim_list(DMPPanel.get_outputs, OutputSync)
    """Blocking `DMPPanel.get_outputs`; in 2.x returns deprecated `OutputSync` wrappers."""
    get_output = _shim_one(DMPPanel.get_output, OutputSync)
    """Blocking `DMPPanel.get_output`; in 2.x returns the deprecated `OutputSync` wrapper."""
    arm_areas = _sync(DMPPanel.arm_areas)
    """Blocking `DMPPanel.arm_areas` (same arguments, result and errors)."""
    disarm_areas = _sync(DMPPanel.disarm_areas)
    """Blocking `DMPPanel.disarm_areas` (same arguments, result and errors)."""
    bypass_zone = _sync(DMPPanel.bypass_zone)
    """Blocking `DMPPanel.bypass_zone` (same arguments, result and errors)."""
    restore_zone = _sync(DMPPanel.restore_zone)
    """Blocking `DMPPanel.restore_zone` (same arguments, result and errors)."""
    set_output = _sync(DMPPanel.set_output)
    """Blocking `DMPPanel.set_output` (same arguments, result and errors)."""
    silence_alarm = _sync(DMPPanel.silence_alarm)
    """Blocking `DMPPanel.silence_alarm` (same arguments, result and errors)."""
    sensor_reset = _sync(DMPPanel.sensor_reset)
    """Blocking `DMPPanel.sensor_reset` (same arguments, result and errors)."""
    get_user_codes = _sync(DMPPanel.get_user_codes)
    """Blocking `DMPPanel.get_user_codes` (same arguments, result and errors)."""
    get_user_profiles = _sync(DMPPanel.get_user_profiles)
    """Blocking `DMPPanel.get_user_profiles` (same arguments, result and errors)."""
    check_code = _sync(DMPPanel.check_code)
    """Blocking `DMPPanel.check_code` (same arguments, result and errors)."""

    @deprecated(
        "DMPPanelSync.refresh() (also reads outputs, and a ?WQ failure fails it; no sync ?WA + ?WB re-read "
        "exists yet, so keep this call for that scope until a scoped refresh lands)"
    )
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
        if (hop := self._listeners.get(server)) is None:
            hop = self._listeners[server] = _LoopHopServer(server, self._runner)
        try:
            self._runner.run(_on_loop(self._target.attach_status_server, hop))
        except DMPConnectionError:  # closed: teardown already ran, so nothing else would remove it
            self._listeners.pop(server, None)
            raise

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
        """Detach status listeners, disconnect (``!V0``) and stop the loop thread (idempotent).

        Keep-alive stops, and the host, port and account are free for a new connection. Later calls raise
        ``DMPConnectionError``. Called from a callback on the loop thread, it does not wait: the logout runs
        as the loop stops.
        """
        self._owner.close()

    def __enter__(self) -> Self:
        """Context manager entry (the panel is not connected by it).

        Returns:
            This facade.
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """Close: disconnect, then stop the loop thread."""
        self.close()

    def __repr__(self) -> str:
        """String representation."""
        return f"<DMPPanelSync {self._target!r}>"
