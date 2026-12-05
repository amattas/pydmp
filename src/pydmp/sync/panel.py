"""``DMPPanelSync``: the blocking face of :class:`~pydmp.panel.DMPPanel`, one line per member."""

import weakref
from typing import Self, final

from ..panel import DMPPanel
from ..session.transport import DEFAULT_PORT
from ._adapter import _sync, _sync_property
from ._legacy import AreaSync, OutputSync, ZoneSync, _EntityShim, _shim_list, _shim_one
from ._runner import LoopThread


async def _build(port: int, reply_timeout: float) -> DMPPanel:
    return DMPPanel(port, reply_timeout)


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
        weakref.finalize(self, self._runner.close)

    connect = _sync(DMPPanel.connect)
    disconnect = _sync(DMPPanel.disconnect)
    is_connected = _sync_property(DMPPanel.is_connected)
    start_keepalive = _sync(DMPPanel.start_keepalive)
    stop_keepalive = _sync(DMPPanel.stop_keepalive)
    update_status = _sync(DMPPanel.update_status)
    update_output_status = _sync(DMPPanel.update_output_status)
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
    sensor_reset = _sync(DMPPanel.sensor_reset)
    get_user_codes = _sync(DMPPanel.get_user_codes)
    get_user_profiles = _sync(DMPPanel.get_user_profiles)
    check_code = _sync(DMPPanel.check_code)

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
