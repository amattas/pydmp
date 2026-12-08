"""``LoopThread``: a private event loop on a daemon thread, the engine of every sync facade."""

from __future__ import annotations

import asyncio
import concurrent.futures
import gc
import subprocess
import sys
import threading
import warnings
from typing import TYPE_CHECKING
from unittest import mock

import pytest

from pydmp.exceptions import DMPConnectionError, DMPTimeoutError
from pydmp.sync._runner import LoopThread

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Iterator

_WAIT = 5.0

# An unclosed runner with a pending background task must not keep the interpreter alive.
_EXIT_SCRIPT = """
import asyncio
from pydmp import DMPPanelSync
from pydmp.sync._runner import LoopThread
runner = LoopThread()
runner.submit(asyncio.sleep(3600))
panel = DMPPanelSync()
"""


async def _raise(exc: BaseException) -> None:
    raise exc


async def _answer() -> int:
    return 42


async def _wait_cancelled(started: threading.Event, cancelled: threading.Event) -> None:
    started.set()
    try:
        await asyncio.sleep(3600)
    except asyncio.CancelledError:
        cancelled.set()
        raise


def _exception_propagates(runner: LoopThread) -> None:
    error = ValueError("boom")
    with pytest.raises(ValueError, match="boom") as caught:
        runner.run(_raise(error))
    assert caught.value is error


def _inside_running_loop(runner: LoopThread) -> None:
    async def main() -> int:
        return runner.run(_answer())

    assert asyncio.run(main()) == 42


def _from_loop_thread(runner: LoopThread) -> None:
    async def reenter() -> int:
        return runner.run(_answer())

    with pytest.raises(RuntimeError, match="deadlock"):
        runner.run(reenter(), timeout=_WAIT)


def _timeout_cancels(runner: LoopThread) -> None:
    started, cancelled = threading.Event(), threading.Event()
    with pytest.raises(DMPTimeoutError):
        runner.run(_wait_cancelled(started, cancelled), timeout=0.05)
    assert started.is_set()
    assert cancelled.wait(_WAIT)


def _after_close(runner: LoopThread) -> None:
    runner.close()
    runner.close()
    assert runner.closed
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(DMPConnectionError, match="closed"):
            runner.run(_answer())
        gc.collect()
    assert [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)] == []


def _close_during_run(runner: LoopThread) -> None:
    started, cancelled = threading.Event(), threading.Event()
    caught: list[Exception] = []

    def worker() -> None:
        try:
            runner.run(_wait_cancelled(started, cancelled))
        except (DMPConnectionError, concurrent.futures.CancelledError) as exc:
            caught.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    assert started.wait(_WAIT)
    runner.close()
    thread.join(_WAIT)
    assert [type(exc) for exc in caught] == [DMPConnectionError]


def _close_reentered_in_submit(runner: LoopThread) -> None:
    # A GC pass inside submit() can run a dropped facade's finalizer, which closes the runner on the same
    # thread (a status listener's): that must refuse the call, not deadlock the listener.
    schedule = asyncio.run_coroutine_threadsafe
    caught: list[Exception] = []

    def finalizer_fires(coro: Coroutine[object, object, int], loop: asyncio.AbstractEventLoop) -> object:
        runner.close()
        return schedule(coro, loop)

    def listener() -> None:
        try:
            runner.submit(_answer())
        except DMPConnectionError as exc:
            caught.append(exc)

    thread = threading.Thread(target=listener, daemon=True)
    with mock.patch.object(asyncio, "run_coroutine_threadsafe", finalizer_fires):
        thread.start()
        thread.join(_WAIT)
    assert not thread.is_alive()
    assert [type(exc) for exc in caught] == [DMPConnectionError]


def _close_releases_first(runner: LoopThread) -> None:
    released: list[threading.Thread] = []

    async def release() -> None:
        released.append(threading.current_thread())
        raise DMPConnectionError("already gone")  # a failed release still closes the runner

    runner.close(release=release)
    runner.close(release=release)  # idempotent: nothing left to release
    assert released == [runner._thread]
    assert runner.closed


def _close_waits_for_cut_release(runner: LoopThread) -> None:
    # A release cut by the bound still finishes its cleanup (the panel frees its guard) before close() returns.
    cleaned = threading.Event()

    async def release() -> None:
        try:
            await asyncio.sleep(3600)
        finally:
            await asyncio.sleep(0.2)
            cleaned.set()

    runner.close(timeout=0.2, release=release)
    assert cleaned.is_set()
    assert not runner._thread.is_alive()


def _close_releases_from_loop_thread(runner: LoopThread) -> None:
    # A finalizer or callback on the loop thread cannot wait, yet the release still runs before the loop stops.
    released: list[threading.Thread] = []

    async def release() -> None:
        released.append(threading.current_thread())

    async def close_here() -> None:
        runner.close(release=release)

    runner.submit(close_here())
    runner._thread.join(_WAIT)
    assert released == [runner._thread]


def _close_cancels_background(runner: LoopThread) -> None:
    started, cancelled = threading.Event(), threading.Event()
    runner.submit(_wait_cancelled(started, cancelled))
    assert started.wait(_WAIT)
    runner.close()
    assert cancelled.is_set()
    assert not runner._thread.is_alive()


def _interpreter_exit(runner: LoopThread) -> None:
    del runner
    argv = [sys.executable, "-c", _EXIT_SCRIPT]
    done = subprocess.run(  # noqa: S603 - fixed argv
        argv, timeout=10, check=False, capture_output=True
    )
    assert (done.returncode, done.stderr) == (0, b"")


@pytest.fixture
def runner() -> Iterator[LoopThread]:
    loop_thread = LoopThread()
    yield loop_thread
    loop_thread.close()


@pytest.mark.parametrize(
    "scenario",
    [
        pytest.param(_exception_propagates, id="exception-propagates"),
        pytest.param(_inside_running_loop, id="inside-running-loop"),
        pytest.param(_from_loop_thread, id="from-loop-thread"),
        pytest.param(_timeout_cancels, id="timeout-cancels"),
        pytest.param(_after_close, id="after-close"),
        pytest.param(_close_during_run, id="close-during-run"),
        pytest.param(_close_reentered_in_submit, id="close-reentered-in-submit"),
        pytest.param(_close_releases_first, id="close-releases-first"),
        pytest.param(_close_waits_for_cut_release, id="close-waits-for-cut-release"),
        pytest.param(_close_releases_from_loop_thread, id="close-releases-from-loop-thread"),
        pytest.param(_close_cancels_background, id="close-cancels-background"),
        pytest.param(_interpreter_exit, id="interpreter-exit"),
    ],
)
def test_loop_thread_contract(runner: LoopThread, scenario: Callable[[LoopThread], None]) -> None:
    scenario(runner)
