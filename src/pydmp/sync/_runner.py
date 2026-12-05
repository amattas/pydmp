"""``LoopThread``: one private event loop on a daemon thread, shared by every call of one sync facade."""

import asyncio
import concurrent.futures
import logging
import threading
from collections.abc import Callable, Coroutine
from typing import final

from ..exceptions import DMPConnectionError, DMPTimeoutError

_LOGGER = logging.getLogger(__name__)


@final
class LoopThread:
    """Run coroutines on a private event loop hosted by a daemon thread.

    Background tasks (keep-alive) keep running between calls. The loop is never installed as any thread's
    current loop, so a caller that already runs its own loop can use it too.
    """

    def __init__(self, *, name: str = "pydmp-sync") -> None:
        """Start the thread and wait until its loop runs.

        Args:
            name: Thread name.
        """
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        self._closed = False
        running = threading.Event()
        self._thread = threading.Thread(target=self._main, args=(running,), name=name, daemon=True)
        self._thread.start()
        running.wait()

    @property
    def closed(self) -> bool:
        """Whether :meth:`close` was called."""
        return self._closed

    def on_loop_thread(self) -> bool:
        """Whether the caller runs on the loop thread (a callback), where a blocking wait would deadlock."""
        return threading.current_thread() is self._thread

    def submit[T](self, coro: Coroutine[object, object, T]) -> concurrent.futures.Future[T]:
        """Schedule ``coro`` on the loop without waiting for it.

        Args:
            coro: The coroutine; it is closed unrun when the runner is closed.

        Returns:
            A future for its result.

        Raises:
            DMPConnectionError: If the runner is closed.
        """
        with self._lock:
            if self._closed:
                coro.close()
                raise DMPConnectionError("sync facade is closed")
            return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def run[T](self, coro: Coroutine[object, object, T], *, timeout: float | None = None) -> T:
        """Run ``coro`` on the loop and block until it finishes.

        Args:
            coro: The coroutine.
            timeout: Seconds to wait; ``None`` waits until it finishes.

        Returns:
            Its result; its exception is raised unchanged.

        Raises:
            RuntimeError: If called from the loop thread itself (a blocking wait there would deadlock).
            DMPConnectionError: If the runner is closed, or another thread closes it during the call (the
                coroutine is cancelled).
            DMPTimeoutError: If ``timeout`` expires (the coroutine is cancelled).
        """
        if self.on_loop_thread():
            coro.close()
            raise RuntimeError("a blocking sync call from the facade's own thread would deadlock")
        future = self.submit(coro)
        try:
            done = concurrent.futures.wait((future,), timeout).done
        except BaseException:  # e.g. KeyboardInterrupt while waiting: the coroutine must not run on
            future.cancel()
            raise
        if not done:
            future.cancel()
            raise DMPTimeoutError(f"sync call did not finish within {timeout} s")
        try:
            return future.result()
        except concurrent.futures.CancelledError as exc:  # only close() cancels a task this call waits on
            raise DMPConnectionError("sync facade was closed during the call") from exc

    def close(self, *, timeout: float = 5.0) -> None:
        """Cancel pending tasks, stop the loop and join the thread (idempotent).

        Called from the loop thread itself (a callback), it only stops the loop and does not wait.

        Args:
            timeout: Seconds to wait for the thread to finish.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._loop.call_soon_threadsafe(self._loop.stop)
        if not self.on_loop_thread():
            self._thread.join(timeout)

    def _main(self, running: threading.Event) -> None:
        loop = self._loop
        loop.call_soon(running.set)
        _LOGGER.debug("Sync loop thread started")
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(_drain(loop))
            loop.close()
            _LOGGER.debug("Sync loop thread stopped")


def shutdown(runner: LoopThread, release: Callable[[], Coroutine[object, object, None]]) -> None:
    """Run ``release()`` on the loop, then close ``runner`` (idempotent, from any thread).

    The facades' ``close()`` and finalizers use it, so the connection is released before the loop stops. A
    release that finds the connection gone, or a runner closed concurrently, is logged at DEBUG (exception
    type only). From the loop thread itself (a callback) a blocking wait would deadlock, so only the runner
    is closed there.

    Args:
        runner: The facade's runner.
        release: Builds the coroutine that releases the connection (it must not reference the facade).
    """
    try:
        if not runner.closed and not runner.on_loop_thread():
            runner.run(release())
    except DMPConnectionError as exc:
        _LOGGER.debug("Release on close skipped: %s", type(exc).__name__)
    finally:
        runner.close()


async def _drain(loop: asyncio.AbstractEventLoop) -> None:
    """Cancel and await every other task, then shut down async generators and the default executor."""
    tasks = asyncio.all_tasks(loop) - {asyncio.current_task(loop)}
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await loop.shutdown_asyncgens()
    await loop.shutdown_default_executor()
