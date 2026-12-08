"""``DMPPanelSync``: the blocking face of :class:`~pydmp.panel.DMPPanel`, one line per member; ``discover_sync``."""

import math
import weakref
from typing import Self, final

from .._compat import deprecated
from ..const.sddp import ALL_INTERFACES, SDDP_GROUP, SDDP_PORT
from ..discovery.scanner import discover
from ..discovery.sddp import DiscoveredPanel
from ..events.model import ParsedEvent
from ..exceptions import DMPConnectionError
from ..panel import DMPPanel
from ..panel.events import EventSource
from ..panel.status import update_status_body
from ..session.transport import DEFAULT_PORT
from ._adapter import _on_loop, _sync, _sync_property
from ._legacy import AreaSync, OutputSync, ZoneSync, _EntityShim, _shim_list, _shim_one
from ._runner import LoopThread


async def _build(port: int, reply_timeout: float, *, allow_hazardous: bool) -> DMPPanel:
    return DMPPanel(port, reply_timeout, allow_hazardous=allow_hazardous)


def _teardown(runner: LoopThread, panel: DMPPanel, listeners: set[EventSource]) -> None:
    """Detach every listener, then disconnect (log out), as the loop stops; never references the facade."""

    async def release() -> None:
        while listeners:  # pop: safe against a concurrent attach or a second close()
            panel.detach_status_server(listeners.pop())
        await panel.disconnect()

    runner.close(release=release)


@final
class _Owner:
    """The connection's owner, held by the facade and by every shim it returned; the last one dropped tears down.

    Acyclic (it never references the facade or a shim), so dropping the last holder finalizes it at once on the
    dropping thread, as in 1.x where a shim kept its panel alive.
    """

    __slots__ = ("__weakref__", "close", "listeners", "panel", "runner")

    def __init__(self, runner: LoopThread, panel: DMPPanel) -> None:
        self.runner, self.panel = runner, panel
        self.listeners: set[EventSource] = set()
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

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        timeout: float = 10.0,
        *,
        allow_hazardous: bool = False,
    ) -> None:
        """Start the loop thread and create the panel on it.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
            allow_hazardous: Allow hazardous commands (docs/guide/safety.md); fixed for the panel's lifetime.

        Raises:
            DMPInvalidParameterError: If ``allow_hazardous`` is not a bool (the loop thread is stopped first).
        """
        runner = LoopThread()
        try:
            panel = runner.run(_build(port, timeout, allow_hazardous=allow_hazardous))
        except BaseException:
            runner.close()
            raise
        self._owner = _Owner(runner, panel)
        self._runner, self._target, self._listeners = runner, self._owner.panel, self._owner.listeners
        self._shims: dict[int, _EntityShim] = {}

    connect = _sync(DMPPanel.connect)
    """Blocking `DMPPanel.connect` (same arguments, result and errors)."""
    disconnect = _sync(DMPPanel.disconnect)
    """Blocking `DMPPanel.disconnect` (same arguments, result and errors)."""
    is_connected = _sync_property(DMPPanel.is_connected)
    """`DMPPanel.is_connected` (a plain read on the calling thread; it works after close)."""
    allow_hazardous = _sync_property(DMPPanel.allow_hazardous)
    """`DMPPanel.allow_hazardous` (a plain read on the calling thread; it works after close)."""
    identity = _sync_property(DMPPanel.identity)
    """`DMPPanel.identity` (a plain read on the calling thread; it works after close)."""
    start_keepalive = _sync(DMPPanel.start_keepalive)
    """Blocking `DMPPanel.start_keepalive` (same arguments, result and errors)."""
    stop_keepalive = _sync(DMPPanel.stop_keepalive)
    """Blocking `DMPPanel.stop_keepalive` (same arguments, result and errors)."""
    refresh = _sync(DMPPanel.refresh)
    """Blocking `DMPPanel.refresh` (same arguments, result and errors)."""
    get_system_status = _sync(DMPPanel.get_system_status)
    """Blocking `DMPPanel.get_system_status` (same arguments, result and errors)."""
    get_inventory = _sync(DMPPanel.get_inventory)
    """Blocking `DMPPanel.get_inventory` (same arguments, result and errors)."""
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
    door_access = _sync(DMPPanel.door_access)
    """Blocking `DMPPanel.door_access` (same arguments, result and errors)."""
    keypad_message = _sync(DMPPanel.keypad_message)
    """Blocking `DMPPanel.keypad_message` (same arguments, result and errors)."""
    get_clock = _sync(DMPPanel.get_clock)
    """Blocking `DMPPanel.get_clock` (same arguments, result and errors)."""
    set_clock = _sync(DMPPanel.set_clock)
    """Blocking `DMPPanel.set_clock` (same arguments, result and errors)."""
    write_user = _sync(DMPPanel.write_user)
    """Blocking `DMPPanel.write_user` (same arguments, result and errors)."""
    delete_user = _sync(DMPPanel.delete_user)
    """Blocking `DMPPanel.delete_user` (same arguments, result and errors)."""
    write_profile = _sync(DMPPanel.write_profile)
    """Blocking `DMPPanel.write_profile` (same arguments, result and errors)."""
    forgive_user = _sync(DMPPanel.forgive_user)
    """Blocking `DMPPanel.forgive_user` (same arguments, result and errors)."""
    get_event_history = _sync(DMPPanel.get_event_history)
    get_user_codes = _sync(DMPPanel.get_user_codes)
    """Blocking `DMPPanel.get_user_codes` (same arguments, result and errors)."""
    get_user_profiles = _sync(DMPPanel.get_user_profiles)
    """Blocking `DMPPanel.get_user_profiles` (same arguments, result and errors)."""
    check_code = _sync(DMPPanel.check_code)
    """Blocking `DMPPanel.check_code` (same arguments, result and errors)."""
    get_zone_programming = _sync(DMPPanel.get_zone_programming)
    """Blocking `DMPPanel.get_zone_programming` (same arguments, result and errors)."""
    get_area_programming = _sync(DMPPanel.get_area_programming)
    """Blocking `DMPPanel.get_area_programming` (same arguments, result and errors)."""
    get_output_programming = _sync(DMPPanel.get_output_programming)
    """Blocking `DMPPanel.get_output_programming` (same arguments, result and errors)."""
    get_device_programming = _sync(DMPPanel.get_device_programming)
    """Blocking `DMPPanel.get_device_programming` (same arguments, result and errors)."""
    get_output_groups = _sync(DMPPanel.get_output_groups)
    """Blocking `DMPPanel.get_output_groups` (same arguments, result and errors)."""
    get_key_fobs = _sync(DMPPanel.get_key_fobs)
    """Blocking `DMPPanel.get_key_fobs` (same arguments, result and errors)."""
    get_holidays = _sync(DMPPanel.get_holidays)
    """Blocking `DMPPanel.get_holidays` (same arguments, result and errors)."""
    get_output_options = _sync(DMPPanel.get_output_options)
    """Blocking `DMPPanel.get_output_options` (same arguments, result and errors)."""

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

    def apply_event(self, event: ParsedEvent, *, include_replays: bool = False) -> bool:
        """Update the zone or area an event names, on this facade's loop (see :meth:`DMPPanel.apply_event`).

        Args:
            event: The event.
            include_replays: Also apply events the panel re-sent late (``is_replay``).

        Returns:
            Whether a zone's or area's state changed.

        Raises:
            DMPConnectionError: If the facade is closed.
        """
        return self._runner.run(_on_loop(self._target.apply_event, event, include_replays=include_replays))

    def attach_status_server(self, server: EventSource) -> None:
        """Apply every event of a Serial 3 listener to this panel (see :meth:`DMPPanel.attach_status_server`).

        The listener may run on any loop or thread: each event is handed to this facade's loop, where the panel
        lives. Attaching the same listener twice is a no-op.

        Args:
            server: The listener (``DMPStatusServer`` or ``DMPStatusServerSync``).

        Raises:
            DMPConnectionError: If the facade is closed.
        """
        self._listeners.add(server)  # close() detaches it, whichever thread attached it
        try:
            self._runner.run(_on_loop(self._target.attach_status_server, server))
        except DMPConnectionError:  # closed: teardown already ran, so nothing else would remove it
            self._listeners.discard(server)
            raise

    def detach_status_server(self, server: EventSource) -> None:
        """Stop applying a listener's events (a listener that is not attached is ignored).

        Args:
            server: The listener.

        Raises:
            DMPConnectionError: If the facade is closed.
        """
        self._listeners.discard(server)
        self._runner.run(_on_loop(self._target.detach_status_server, server))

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


def discover_sync(
    *,
    timeout: float = 3.0,
    bind: str = ALL_INTERFACES,
    target: tuple[str, int] = (SDDP_GROUP, SDDP_PORT),
) -> list[DiscoveredPanel]:
    """Blocking :func:`~pydmp.discover`, on a private loop thread (works inside a running event loop too).

    Args:
        timeout: Seconds to collect replies.
        bind: Local IPv4 address to send from; also the multicast interface unless it is ``0.0.0.0``.
        target: Where the search goes: the SDDP group, or one panel's address (unicast is **[bench]**).

    Returns:
        The panels found, sorted by MAC; ``[]`` when nothing answers.

    Raises:
        DMPDiscoveryError: As :func:`~pydmp.discover`: a non-finite ``timeout``, a bad ``target``, or the socket
            cannot be created, configured or bound, or the search cannot be sent.
        DMPTimeoutError: If the search outlives ``timeout`` by more than 2 seconds.
    """
    # A non-finite timeout gets no wall-clock limit here: discover() refuses it before opening a socket.
    limit = timeout + 2.0 if math.isfinite(timeout) else None
    runner = LoopThread(name="pydmp-discover")
    try:
        return runner.run(discover(timeout=timeout, bind=bind, target=target), timeout=limit)
    finally:
        runner.close()
