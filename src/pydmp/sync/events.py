"""``DMPStatusServerSync``: the blocking face of :class:`~pydmp.events.server.DMPStatusServer`."""

import weakref
from typing import Self, final

from ..events.model import EventCallback
from ..events.server import DMPStatusServer
from ..exceptions import DMPConnectionError
from ..model.types import Unsubscribe
from ._adapter import _sync, _sync_property
from ._runner import LoopThread


async def _build(
    host: str, port: int, *, queue_size: int, max_connections: int, idle_timeout: float
) -> DMPStatusServer:
    return DMPStatusServer(
        host, port, queue_size=queue_size, max_connections=max_connections, idle_timeout=idle_timeout
    )


@final
class DMPStatusServerSync:
    """A Serial 3 listener for synchronous code, running on a private event loop hosted by a daemon thread.

    Frames are acknowledged and dispatched on that thread while your code runs; subscriber callbacks run there
    too, one event at a time, so a callback must not block for long and must not call a blocking method of a
    ``DMPPanelSync`` it owns from that thread (pass the listener to ``DMPPanelSync.attach_status_server``
    instead, which hands each event to the panel's own loop). Call :meth:`close` (or use ``with``) to stop it.
    """

    _runner: LoopThread
    _target: DMPStatusServer

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5001,
        *,
        queue_size: int = 256,
        max_connections: int = 8,
        idle_timeout: float = 300.0,
    ) -> None:
        """Start the loop thread and create a stopped listener on it.

        Args:
            host: Address to bind.
            port: Port to bind; ``0`` picks a free one (read :attr:`port` after :meth:`start`).
            queue_size: Events held for dispatch (at least 1); when full the oldest is dropped.
            max_connections: Panel connections served at once (at least 1); more are closed at accept.
            idle_timeout: Seconds (above 0) a connection may go without a valid frame before it is closed.

        Raises:
            DMPInvalidParameterError: If a limit is out of range (the loop thread is stopped again).
        """
        self._runner = LoopThread(name="pydmp-s3")
        try:
            self._target = self._runner.run(
                _build(host, port, queue_size=queue_size, max_connections=max_connections, idle_timeout=idle_timeout)
            )
        except BaseException:
            self._runner.close()
            raise
        weakref.finalize(self, self._runner.close)

    start = _sync(DMPStatusServer.start)
    stop = _sync(DMPStatusServer.stop)
    last_event_at = _sync_property(DMPStatusServer.last_event_at)
    port = _sync_property(DMPStatusServer.port)

    def subscribe(self, callback: EventCallback) -> Unsubscribe:
        """Call ``callback`` with each dispatched event, on the listener's loop thread (see ``DMPStatusServer``).

        Args:
            callback: Called with each ``ParsedEvent``; sync, or async (awaited on that thread's loop).

        Returns:
            A function that removes the callback (idempotent, callable from any thread).

        Raises:
            DMPConnectionError: If the facade is closed (the callback would never run).
        """
        if self._runner.closed:
            raise DMPConnectionError("sync facade is closed")
        return self._target.subscribe(callback)

    def close(self) -> None:
        """Stop the listener and the loop thread (idempotent); later calls raise ``DMPConnectionError``."""
        if self._runner.closed:
            return
        try:
            self.stop()
        finally:
            self._runner.close()

    def __enter__(self) -> Self:
        """Context manager entry (the listener is not started by it).

        Returns:
            This facade.
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop the listener, then the loop thread."""
        self.close()
