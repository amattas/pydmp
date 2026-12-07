"""``DMPPanelSync``: the blocking face of :class:`~pydmp.panel.DMPPanel`, one line per member; ``discover_sync``."""

import weakref
from typing import Self, final

from .._compat import deprecated
from ..discovery.scanner import discover
from ..discovery.sddp import SDDP_GROUP, SDDP_PORT, DiscoveredPanel
from ..events.model import ParsedEvent
from ..panel import DMPPanel
from ..panel.events import EventSource
from ..panel.status import update_status_body
from ..session.transport import DEFAULT_PORT
from ._adapter import _on_loop, _sync, _sync_property
from ._legacy import AreaSync, OutputSync, ZoneSync, _EntityShim, _shim_list, _shim_one
from ._runner import LoopThread


async def _build(port: int, reply_timeout: float, *, allow_hazardous: bool) -> DMPPanel:
    return DMPPanel(port, reply_timeout, allow_hazardous=allow_hazardous)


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

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0, *, allow_hazardous: bool = False) -> None:
        """Start the loop thread and create the panel on it.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
            allow_hazardous: Allow hazardous commands (docs/guide/safety.md); fixed for the panel's lifetime.
        """
        self._runner = LoopThread()
        self._target = self._runner.run(_build(port, timeout, allow_hazardous=allow_hazardous))
        self._shims: dict[int, _EntityShim] = {}
        weakref.finalize(self, self._runner.close)

    connect = _sync(DMPPanel.connect)
    disconnect = _sync(DMPPanel.disconnect)
    is_connected = _sync_property(DMPPanel.is_connected)
    allow_hazardous = _sync_property(DMPPanel.allow_hazardous)
    identity = _sync_property(DMPPanel.identity)
    start_keepalive = _sync(DMPPanel.start_keepalive)
    stop_keepalive = _sync(DMPPanel.stop_keepalive)
    refresh = _sync(DMPPanel.refresh)
    get_system_status = _sync(DMPPanel.get_system_status)
    get_inventory = _sync(DMPPanel.get_inventory)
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
    door_access = _sync(DMPPanel.door_access)
    keypad_message = _sync(DMPPanel.keypad_message)
    get_clock = _sync(DMPPanel.get_clock)
    set_clock = _sync(DMPPanel.set_clock)
    write_user = _sync(DMPPanel.write_user)
    delete_user = _sync(DMPPanel.delete_user)
    write_profile = _sync(DMPPanel.write_profile)
    forgive_user = _sync(DMPPanel.forgive_user)
    get_event_history = _sync(DMPPanel.get_event_history)
    get_user_codes = _sync(DMPPanel.get_user_codes)
    get_user_profiles = _sync(DMPPanel.get_user_profiles)
    check_code = _sync(DMPPanel.check_code)
    get_zone_programming = _sync(DMPPanel.get_zone_programming)
    get_area_programming = _sync(DMPPanel.get_area_programming)
    get_output_programming = _sync(DMPPanel.get_output_programming)
    get_device_programming = _sync(DMPPanel.get_device_programming)
    get_output_groups = _sync(DMPPanel.get_output_groups)
    get_key_fobs = _sync(DMPPanel.get_key_fobs)
    get_holidays = _sync(DMPPanel.get_holidays)
    get_output_options = _sync(DMPPanel.get_output_options)

    @deprecated("DMPPanelSync.refresh()")
    def update_status(self) -> None:
        """Update status of all areas and zones from panel (one :meth:`refresh`; returns ``None``).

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
        self._runner.run(_on_loop(self._target.attach_status_server, server))

    def detach_status_server(self, server: EventSource) -> None:
        """Stop applying a listener's events (a listener that is not attached is ignored).

        Args:
            server: The listener.

        Raises:
            DMPConnectionError: If the facade is closed.
        """
        self._runner.run(_on_loop(self._target.detach_status_server, server))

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


def discover_sync(
    *,
    timeout: float = 3.0,
    bind: str = "0.0.0.0",  # noqa: S104 - a search must reach every interface by default  # nosec B104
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
        DMPDiscoveryError: If the socket cannot be created, configured or bound, or the search cannot be sent.
        DMPTimeoutError: If the search outlives ``timeout`` by more than 2 seconds.
    """
    runner = LoopThread(name="pydmp-discover")
    try:
        return runner.run(discover(timeout=timeout, bind=bind, target=target), timeout=timeout + 2.0)
    finally:
        runner.close()
