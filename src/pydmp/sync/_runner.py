"""``LoopThread``: one private event loop on a daemon thread, shared by every call of one sync facade."""

import asyncio
import concurrent.futures
import logging
import threading
from collections.abc import Callable, Coroutine
from typing import final

from ..exceptions import DMPConnectionError, DMPError, DMPTimeoutError

_LOGGER = logging.getLogger(__name__)

type Release = Callable[[], Coroutine[object, object, None]]

_JOIN_MARGIN = 1.0  # seconds past the release bound: a cut release's cleanup (socket close) and the drain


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
        # Reentrant: a GC pass inside submit() can run a dropped facade's finalizer, which closes this runner on
        # the same thread.
        self._lock = threading.RLock()
        self._closed = False
        self._release: tuple[Release, float] | None = None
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
            DMPConnectionError: If the runner is closed, also by a close() re-entered during this call.
        """
        with self._lock:
            if self._closed:
                coro.close()
                raise DMPConnectionError("sync facade is closed")
            try:
                return asyncio.run_coroutine_threadsafe(coro, self._loop)
            except RuntimeError:  # the loop was closed by a close() re-entered here (a GC finalizer)
                coro.close()
                raise DMPConnectionError("sync facade is closed") from None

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

    def close(self, *, timeout: float = 5.0, release: Release | None = None) -> None:
        """Refuse new calls, run ``release()``, cancel pending tasks, stop the loop and join the thread.

        Idempotent: only the first call's ``release`` runs. The release runs on the loop thread once the loop
        stops, whichever thread closes, bounded by ``timeout``; a release that fails or times out is logged at
        DEBUG (exception type only). Called from the loop thread itself (a callback or a finalizer), it does
        not wait.

        Args:
            timeout: Seconds the release may run; the thread gets one more second to finish the release's
                cleanup after a cut, and the drain.
            release: Builds the coroutine that releases the connection (it must not reference the facade).
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if release is not None:
                self._release = (release, timeout)
            self._loop.call_soon_threadsafe(self._loop.stop)
        if not self.on_loop_thread():
            self._thread.join(timeout + _JOIN_MARGIN)

    def _main(self, running: threading.Event) -> None:
        loop = self._loop
        loop.call_soon(running.set)
        _LOGGER.debug("Sync loop thread started")
        try:
            loop.run_forever()
        finally:
            if self._release is not None:
                loop.run_until_complete(_release_quietly(*self._release))
            loop.run_until_complete(_drain(loop))
            loop.close()
            _LOGGER.debug("Sync loop thread stopped")


async def _release_quietly(release: Release, timeout: float) -> None:  # noqa: ASYNC109 - the close() bound
    """Await ``release()`` within ``timeout``; its failure must not stop the loop from closing."""
    try:
        async with asyncio.timeout(timeout):
            await release()
    except (DMPError, TimeoutError) as exc:
        _LOGGER.debug("Release on close failed: %s", type(exc).__name__)


async def _drain(loop: asyncio.AbstractEventLoop) -> None:
    """Cancel and await every other task, then shut down async generators and the default executor."""
    tasks = asyncio.all_tasks(loop) - {asyncio.current_task(loop)}
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await loop.shutdown_asyncgens()
    await loop.shutdown_default_executor()
