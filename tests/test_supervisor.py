"""``PanelSupervisor``: reconnect with backoff, re-login after ``+V``, stop on a rejected key, availability."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPAuthenticationError, DMPError
from pydmp.panel import DMPPanel
from pydmp.session.supervisor import Availability, PanelCredentials, PanelSupervisor
from pydmp.wire.codes import AuthFailure

from .fakes import ManualClock

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydmp.model.snapshot import PanelSnapshot
    from pydmp.testing import FakePanel

A, U, F, S = Availability.AVAILABLE, Availability.UNAVAILABLE, Availability.AUTH_FAILED, Availability.STOPPED


@dataclass(frozen=True)
class Row:
    """One supervisor scenario: login replies scripted after (or before) start, a trigger, what follows."""

    trigger: str  # none | drop | expire | stop
    states: tuple[Availability, ...]
    sleeps: tuple[float, ...] = ()
    resyncs: int = 0
    logins: int = 1
    scripted: tuple[str, ...] = ()
    start_refused: AuthFailure | None = None


ROWS = {
    "start-ok": Row("none", (A,)),
    "drop-reconnects-after-10s": Row("drop", (A, U, A), (10.0,), resyncs=1, logins=2),
    "busy-backs-off": Row("drop", (A, U, A), (10.0, 20.0, 40.0, 80.0, 160.0, 300.0), 1, 7, ("-VB",) * 5),
    "wrong-key-is-terminal": Row("drop", (A, U, F), (10.0,), logins=2, scripted=("-VC",)),
    "account-mismatch-is-terminal": Row("drop", (A, U, F), (10.0,), logins=2, scripted=("-VU",)),
    "+V-relogs-in-at-once": Row("expire", (A,), resyncs=1, logins=2),
    "start-busy-raises": Row("none", (U,), scripted=("-VB",), start_refused=AuthFailure.BUSY),
    "stop-mid-backoff": Row("stop", (A, U, S), (10.0,)),
}


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - the fake records on its own thread
            await asyncio.sleep(0.01)


def _logins(fake: FakePanel) -> int:
    return sum(frame[6:9] == b"!V2" for frame in fake.requests)


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("row", [pytest.param(row, id=name) for name, row in ROWS.items()])
async def test_supervisor_transitions(fake_panel: FakePanel, row: Row) -> None:
    panel = DMPPanel(port=fake_panel.port, timeout=1.0)
    resyncs: list[PanelSnapshot] = []

    async def resync() -> PanelSnapshot:
        # The documented resync is panel.refresh (it returns the snapshot).
        resyncs.append(await panel.refresh())
        return resyncs[-1]

    clock = ManualClock(gated=row.trigger == "stop")
    credentials = PanelCredentials(host=fake_panel.host, account="1", remote_key=fake_panel.scenario.key)
    supervisor = PanelSupervisor(panel, credentials, resync=resync, clock=clock)
    states: list[Availability] = []
    supervisor.on_availability_change(lambda state, _error: states.append(state))
    if row.start_refused is not None:
        fake_panel.script("!V2", *row.scripted)
        with pytest.raises(DMPAuthenticationError) as refused:
            await supervisor.start()
        assert refused.value.reason is row.start_refused
        assert isinstance(supervisor.last_error, DMPError)
    else:
        await supervisor.start()
        for reply in row.scripted:
            fake_panel.script("!V2", reply)
    if row.trigger in {"drop", "stop"}:
        fake_panel.drop()
    elif row.trigger == "expire":
        fake_panel.expire_session()
    if row.trigger == "stop":
        await _until(lambda: clock.sleeps == [10.0])
        await supervisor.stop()
    await _until(lambda: tuple(states) == row.states and len(resyncs) == row.resyncs)
    await asyncio.sleep(0.05)  # nothing further happens
    assert (tuple(states), tuple(clock.sleeps), len(resyncs), _logins(fake_panel)) == (
        row.states,
        row.sleeps,
        row.resyncs,
        row.logins,
    )
    assert panel.is_connected is (states[-1] is A)
    assert "remote_key" not in repr(credentials)
    assert fake_panel.scenario.key not in repr(supervisor)
    await supervisor.stop()
    assert supervisor.availability is S
    assert not panel.is_connected
