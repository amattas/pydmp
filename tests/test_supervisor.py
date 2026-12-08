"""``PanelSupervisor``: reconnect with backoff, re-login after ``+V``, stop on a rejected key, availability."""

from __future__ import annotations

import asyncio
import gc
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPAuthenticationError, DMPError, DMPInvalidParameterError
from pydmp.panel import DMPPanel
from pydmp.session import supervisor as supervisor_mod
from pydmp.session.supervisor import Availability, Backoff, PanelCredentials, PanelSupervisor
from pydmp.session.transport import Transport
from pydmp.wire.codes import AuthFailure

from .fakes import ManualClock

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp.model.snapshot import PanelSnapshot
    from pydmp.testing import FakePanel

A, U, F, S = Availability.AVAILABLE, Availability.UNAVAILABLE, Availability.AUTH_FAILED, Availability.STOPPED


@dataclass(frozen=True)
class Row:
    """One supervisor scenario: login replies scripted after (or before) start, a trigger, what follows."""

    trigger: str  # none | drop | expire | stop | restart | restart-in-resync | stop-in-resync | stop-in-hung-resync
    states: tuple[Availability, ...]
    sleeps: tuple[float, ...] = ()
    resyncs: int = 0
    logins: int = 1
    scripted: tuple[str, ...] = ()
    start_refused: AuthFailure | None = None
    idle: float = 0.0  # seconds the session lived before the trigger
    fault: str = ""  # drop/raise/block/slow/hang/swallow-in-resync | drop/stop-in-callback | stop-in-connect


ROWS = {
    "start-ok": Row("none", (A,)),
    "drop-reconnects-after-10s": Row("drop", (A, U, A), (10.0,), resyncs=1, logins=2),
    "busy-backs-off": Row("drop", (A, U, A), (10.0, 20.0, 40.0, 80.0, 160.0, 300.0), 1, 7, ("-VB",) * 5),
    "wrong-key-is-terminal": Row("drop", (A, U, F), (10.0,), logins=2, scripted=("-VC",)),
    "account-mismatch-is-terminal": Row("drop", (A, U, F), (10.0,), logins=2, scripted=("-VU",)),
    "+V-relogs-in-at-once": Row("expire", (A,), resyncs=1, logins=2, idle=90.0),
    "+V-soon-after-login-backs-off": Row("expire", (A, U, A), (10.0,), resyncs=1, logins=2),
    "start-busy-raises": Row("none", (U,), scripted=("-VB",), start_refused=AuthFailure.BUSY),
    "stop-mid-backoff": Row("stop", (A, U, S), (10.0,)),
    "lost-during-resync": Row("drop", (A, U, A), (10.0, 20.0), resyncs=2, logins=3, fault="drop-in-resync"),
    "resync-raises": Row("drop", (A, U, A), (10.0, 20.0), resyncs=2, logins=3, fault="raise-in-resync"),
    "lost-in-available-callback": Row("drop", (A, U, A, U, A), (10.0, 10.0), 2, 3, fault="drop-in-callback"),
    "stop-from-callback": Row("drop", (A, U, S), fault="stop-in-callback"),
    "stop-during-start": Row("none", (), fault="stop-in-connect"),  # never leaves STOPPED
    "restart-mid-backoff": Row("restart", (A, U, A, U), (10.0, 10.0), logins=2),
    # start() again (refused -VB) while the reconnect's resync waits for a reply: nothing reconnects after it.
    "restart-in-resync": Row("restart-in-resync", (A, U), (10.0,), resyncs=1, logins=3, fault="block-in-resync"),
    # stop() while the reconnect's resync has a request on the wire: the attempt finishes, then !V0 logs out.
    "stop-in-resync": Row("stop-in-resync", (A, U, S), (10.0,), resyncs=1, logins=2, fault="slow-in-resync"),
    # stop() while the reconnect's resync never returns: stop() waits ATTEMPT_WAIT_SECONDS, cancels it, waits for
    # the resync's cleanup on that cancel, then !V0.
    "stop-in-hung-resync": Row("stop-in-hung-resync", (A, U, S), (10.0,), 1, 2, fault="hang-in-resync"),
    # As above with the resync hung in a request (!E001 never answered): the cancel closes that socket, no !V0.
    "stop-in-hung-resync-request": Row("stop-in-hung-resync", (A, U, S), (10.0,), 1, 2, fault="block-in-resync"),
    # A resync that swallows the cancel is abandoned: stop() returns after the second wait and reports STOPPED;
    # nothing is reported when that resync later fails.
    "stop-in-resync-ignoring-cancel": Row("stop-in-hung-resync", (A, U, S), (10.0,), 1, 2, fault="swallow-in-resync"),
}


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - the fake records on its own thread
            await asyncio.sleep(0.01)


def _logins(fake: FakePanel) -> int:
    return sum(frame[6:9] == b"!V2" for frame in fake.requests)


def _since_last_login(fake: FakePanel) -> tuple[bytes, ...]:
    requests = tuple(fake.requests)
    last = max(i for i, frame in enumerate(requests) if frame[6:9] == b"!V2")
    return requests[last + 1 :]


@dataclass
class _Observer:
    """Records availability and resyncs, and injects the row's fault through them."""

    row: Row
    fake: FakePanel
    panel: DMPPanel
    supervisor: PanelSupervisor | None = None
    states: list[Availability] = field(default_factory=list)
    resyncs: int = 0
    resync_cancelled: bool = False
    connected_after_cleanup: bool | None = None
    released: asyncio.Event = field(default_factory=asyncio.Event)
    resync_ended: bool = False

    async def resync(self) -> PanelSnapshot:
        # The documented resync is panel.refresh (it returns the snapshot).
        self.resyncs += 1
        snapshot = await self.panel.refresh()
        try:
            await self._resync_fault()
        except asyncio.CancelledError:
            self.resync_cancelled = True
            if self.row.fault == "hang-in-resync":  # cleanup on the cancel, which stop() waits for
                await asyncio.sleep(0.05)
                self.connected_after_cleanup = self.panel.is_connected
            if self.row.fault != "swallow-in-resync":
                raise
            await self.released.wait()  # still running after stop() returned
            self.resync_ended = True
            raise RuntimeError("resync bug after its cancel") from None
        return snapshot

    async def _resync_fault(self) -> None:
        if self.resyncs == 1 and self.row.fault == "drop-in-resync":
            self.fake.drop()
            await asyncio.sleep(0.1)  # the new connection is lost before resync returns
        if self.resyncs == 1 and self.row.fault == "raise-in-resync":
            raise RuntimeError("resync bug")
        if self.resyncs == 1 and self.row.fault == "block-in-resync":
            self.fake.script("!E001")  # recorded, never answered
            await self.panel.sensor_reset()
        if self.resyncs == 1 and self.row.fault == "slow-in-resync":
            # After the new keep-alive's first !H (a !H on the wire at disconnect is cancelled, with no !V0);
            # refresh() may have sent its scans after it, so look for an !H since the reconnect's login.
            await _until(lambda: b"@    1!H\r" in _since_last_login(self.fake))
            await self.panel.sensor_reset()  # its send lingers 0.2 s after the frame is on the wire
        if self.resyncs == 1 and self.row.fault in {"hang-in-resync", "swallow-in-resync"}:
            await asyncio.Event().wait()  # never returns

    async def changed(self, state: Availability, _error: DMPError | None) -> None:
        self.states.append(state)
        if self.row.fault == "drop-in-callback" and state is A and self.states.count(A) == 2:
            self.fake.drop()
            await asyncio.sleep(0.1)  # the new connection is lost while callbacks still run
        if self.row.fault == "stop-in-callback" and state is U:
            assert self.supervisor is not None
            await self.supervisor.stop()


async def _start(supervisor: PanelSupervisor, fake: FakePanel, row: Row) -> None:
    if row.start_refused is None:
        await supervisor.start()
        for reply in row.scripted:
            fake.script("!V2", reply)
        return
    fake.script("!V2", *row.scripted)
    with pytest.raises(DMPAuthenticationError) as refused:
        await supervisor.start()
    assert refused.value.reason is row.start_refused
    assert isinstance(supervisor.last_error, DMPError)


async def _trigger(supervisor: PanelSupervisor, observer: _Observer, clock: ManualClock) -> None:
    row, fake = observer.row, observer.fake
    if row.trigger in {"drop", "stop", "restart", "restart-in-resync", "stop-in-resync", "stop-in-hung-resync"}:
        fake.drop()
    elif row.trigger == "expire":
        clock.now += row.idle
        fake.expire_session()
    if row.trigger in {"stop", "restart"}:
        await _until(lambda: clock.sleeps == [10.0])
        await (supervisor.stop() if row.trigger == "stop" else supervisor.start())
    if row.trigger == "restart-in-resync":
        await _until(lambda: b"@    1!E001\r" in fake.requests)
        fake.script("!V2", "-VB")
        with pytest.raises(DMPAuthenticationError):
            await supervisor.start()
    if row.trigger == "stop-in-resync":
        await _until(lambda: b"@    1!E001\r" in fake.requests)
        await supervisor.stop()
        assert fake.requests[-2:] == (b"@    1!E001\r", b"@    1!V0\r")
    if row.trigger == "stop-in-hung-resync":
        await _stop_in_hung_resync(supervisor, observer)
    if row.trigger == "restart":  # the restart's connection is supervised, not the stale reconnect's
        await _until(lambda: observer.states.count(A) == 2)
        fake.drop()


async def _stop_in_hung_resync(supervisor: PanelSupervisor, observer: _Observer) -> None:
    """``stop()`` while the reconnect's ``resync`` does not return before ``ATTEMPT_WAIT_SECONDS``."""
    row, fake = observer.row, observer.fake
    on_wire = row.fault == "block-in-resync"
    await _until(lambda: (b"@    1!E001\r" in fake.requests) if on_wire else observer.resyncs == 1)
    async with asyncio.timeout(2):  # bounded by twice ATTEMPT_WAIT_SECONDS (0.2 s here)
        await supervisor.stop()
    assert (observer.resync_cancelled, supervisor.availability) == (True, S)
    if row.fault == "hang-in-resync":  # stop() waited for the cleanup; the session left open is logged out
        assert (observer.connected_after_cleanup, fake.requests[-1]) == (True, b"@    1!V0\r")
    if on_wire:  # the cancel landed while !E001 waited for its reply: that socket closed without !V0
        await asyncio.sleep(0.05)
        assert fake.requests[-1] == b"@    1!E001\r"
    if row.fault == "swallow-in-resync":
        observer.released.set()
        await _until(lambda: observer.resync_ended)


def _lingering_send(send: Callable[[Transport, bytes], Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """``Transport.send`` that stays in the call 0.2 s after an ``!E001`` frame is written."""

    async def lingering(self: Transport, frame: bytes) -> None:
        await send(self, frame)
        if b"!E001" in frame:
            await asyncio.sleep(0.2)

    return lingering


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("row", [pytest.param(row, id=name) for name, row in ROWS.items()])
async def test_supervisor_transitions(fake_panel: FakePanel, row: Row, monkeypatch: pytest.MonkeyPatch) -> None:
    panel = DMPPanel(port=fake_panel.port, timeout=1.0)
    observer = _Observer(row, fake_panel, panel)
    clock = ManualClock(gated=row.trigger in {"stop", "restart"})
    credentials = PanelCredentials(host=fake_panel.host, account="1", remote_key=fake_panel.scenario.key)
    supervisor = observer.supervisor = PanelSupervisor(panel, credentials, resync=observer.resync, clock=clock)
    supervisor.on_availability_change(observer.changed)
    later: list[Availability] = []  # a second callback never gets a stale state after a nested stop()
    supervisor.on_availability_change(lambda state, _error: later.append(state))
    if row.fault == "stop-in-connect":  # stop() runs while start() is still connecting
        connect = panel.connect

        async def stopped_then_connect(host: str, account: str, remote_key: str) -> None:
            await supervisor.stop()
            await connect(host, account, remote_key)

        monkeypatch.setattr(panel, "connect", stopped_then_connect)
    if row.fault == "slow-in-resync":
        monkeypatch.setattr(Transport, "send", _lingering_send(Transport.send))
    if row.trigger == "stop-in-hung-resync":
        monkeypatch.setattr(supervisor_mod, "ATTEMPT_WAIT_SECONDS", 0.2)
    unhandled: list[dict[str, object]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: unhandled.append(context))
    await _start(supervisor, fake_panel, row)
    await _trigger(supervisor, observer, clock)
    await _until(lambda: tuple(observer.states) == row.states and observer.resyncs == row.resyncs)
    await asyncio.sleep(0.05)  # nothing further happens
    assert (tuple(observer.states), tuple(clock.sleeps), observer.resyncs, _logins(fake_panel)) == (
        row.states,
        row.sleeps,
        row.resyncs,
        row.logins,
    )
    assert panel.is_connected is (observer.states[-1:] == [A])
    assert later[-1:] == observer.states[-1:]
    assert "remote_key" not in repr(credentials)
    assert fake_panel.scenario.key not in repr(supervisor)
    await supervisor.stop()
    assert supervisor.availability is S
    assert not panel.is_connected
    gc.collect()
    assert unhandled == []  # e.g. no task exception was never retrieved


@pytest.mark.parametrize(
    "backoff",
    [
        pytest.param({"initial": 0.0}, id="zero-initial"),
        pytest.param({"initial": -1.0}, id="negative-initial"),
        pytest.param({"factor": 0.5}, id="shrinking-factor"),
        pytest.param({"initial": 20.0, "maximum": 10.0}, id="maximum-below-initial"),
        pytest.param({"maximum": float("nan")}, id="nan"),
        pytest.param({"factor": float("inf")}, id="infinite"),
    ],
)
def test_backoff_rejects_delays_that_never_back_off(backoff: dict[str, float]) -> None:
    # A zero, shrinking or non-finite delay would reconnect (and send !V2) as fast as connections fail.
    with pytest.raises(DMPInvalidParameterError):
        Backoff(**backoff)
