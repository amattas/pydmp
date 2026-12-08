"""Integration-flavored panel behaviors: keepalive lifecycle, check_code caching paths, and paginated fetch loops."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import (
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPInvalidResponseError,
    DMPSessionExpiredError,
    DMPTimeoutError,
)
from pydmp.model.snapshot import Inventory
from pydmp.panel import DMPPanel
from pydmp.session.keepalive import KeepAlive
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer
from pydmp.testing.scenario import TEST_USER
from pydmp.wire import registry
from pydmp.wire.pages.system import decode_inventory
from pydmp.wire.spec import CursorGroup
from tests.fakes import ManualClock

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp.model.users import UserCode
    from pydmp.testing import FakePanel


def _keep_alives(fake: FakePanel) -> int:
    return sum(frame[6:-1] == b"!H" for frame in fake.requests)


async def _inventory(session: Session) -> Inventory:
    async with session.cursor(CursorGroup.STATUS):
        return decode_inventory(await session.expect_data(registry.INVENTORY.build()))


async def _arrange(fake: FakePanel, session: Session, setup: tuple[str, ...] | str) -> asyncio.Task[Inventory] | None:
    """Script the fake for one row; the slow-inventory row also starts its ``?WX`` (returned)."""
    if isinstance(setup, tuple):
        for reply in setup:
            fake.script("!H", reply)
    elif setup == "hold":
        fake.hold()
    elif setup == "slow-inventory":
        fake.delay("?WX", 0.4)
        inventory = asyncio.create_task(_inventory(session))
        await asyncio.sleep(0.05)  # ?WX is on the wire before the first !H
        return inventory
    return None


@pytest.mark.parametrize(
    ("setup", "lost", "sent"),
    [
        pytest.param((), None, 3, id="ok"),
        pytest.param(
            ("--", "--", "*H", "--", "--", "--"),
            DMPTimeoutError,
            6,
            id="miss-count-and-reset",
        ),
        pytest.param("hold", DMPTimeoutError, 3, id="silence"),
        pytest.param("expire_session", DMPSessionExpiredError, 1, id="unsolicited-+V"),
        # Inventory ?WX answered after 0.4 s, past the 0.2 s session timeout but inside its own 60 s: the !H
        # waits for the wire and counts no miss; the inventory read succeeds.
        pytest.param("slow-inventory", None, 3, id="slow-?WX-no-miss"),
    ],
)
async def test_keepalive_reply_handling(
    fake_panel: FakePanel,
    *,
    setup: tuple[str, ...] | str,
    lost: type[Exception] | None,
    sent: int,
) -> None:
    # Keep-alive !H: only *H counts. A *H resets the miss count; 3 consecutive misses (a reply that is not
    # *H, or none: a !H timeout leaves the session open) report DMPTimeoutError once; the panel's +V reports
    # DMPSessionExpiredError at once. The period is measured send to send.
    session = Session(account=fake_panel.scenario.account, pacer=IntervalPacer(0))
    await session.open(fake_panel.host, fake_panel.port, timeout=0.2)
    await session.login(fake_panel.scenario.key)
    reported: list[Exception] = []
    done = asyncio.Event()

    def on_lost(exc: Exception) -> None:
        reported.append(exc)
        done.set()

    # The +V row sleeps until woken: the expiry must end the sleep at once, not at the next tick.
    clock = ManualClock(step=0.25, gated=setup == "expire_session")
    keep_alive = KeepAlive(session, interval=10.0, on_lost=on_lost, clock=clock)
    inventory = await _arrange(fake_panel, session, setup)
    keep_alive.start()
    if setup == "expire_session":
        while not clock.sleeps:  # noqa: ASYNC110 - the loop sleeps after its first !H
            await asyncio.sleep(0.01)
        fake_panel.expire_session()
    if lost is None:
        async with asyncio.timeout(5):  # a lost keep-alive stops sending: fail, never hang
            while _keep_alives(fake_panel) < sent and not done.is_set():  # noqa: ASYNC110 - fake's own thread
                await asyncio.sleep(0.01)
    else:
        await asyncio.wait_for(done.wait(), timeout=5)
    await keep_alive.stop()
    await keep_alive.stop()
    await asyncio.sleep(0.05)
    assert [type(exc) for exc in reported] == ([] if lost is None else [lost])
    if inventory is not None:
        assert await inventory == Inventory(areas=2, zones=3, users=0, unlabelled=(0, 0))
    assert (_keep_alives(fake_panel) >= sent) if lost is None else (_keep_alives(fake_panel) == sent)
    # Send to send: each sleep is the interval minus the time the !H took (one clock step here).
    assert set(clock.sleeps) == {10.0 - clock.step}
    # The keep-alive never closes the session itself; only the panel's +V ends it (then it is not connected).
    assert session.is_connected is (lost is not DMPSessionExpiredError)
    await session.close()


def _user_scans(fake: FakePanel) -> int:
    return sum(frame[6:-1] == b"?P=0000" for frame in fake.requests)


async def _refresh_hit(panel: DMPPanel, fake: FakePanel) -> None:
    # Empty cache: the refresh loads the code (or the PIN) and finds it.
    found = await panel.check_code(TEST_USER.code)
    assert found == TEST_USER
    assert await panel.check_code(TEST_USER.pin, refresh_if_missing=False) == TEST_USER
    assert _user_scans(fake) == 1


async def _miss_no_refresh(panel: DMPPanel, fake: FakePanel) -> None:
    # The first refresh finds no user; without refresh_if_missing the miss is final, although a second
    # refresh would find the code.
    fake.script("?P=0000", "*P=----")
    assert await panel.check_code(TEST_USER.code, refresh_if_missing=False) is None
    # A loaded but empty cache is still loaded: the next lookup without refresh does not read the users again.
    assert await panel.check_code(TEST_USER.code, refresh_if_missing=False) is None
    assert _user_scans(fake) == 1


async def _cold_miss_one_scan(panel: DMPPanel, fake: FakePanel) -> None:
    # A miss right after the first read of the users does not read them a second time.
    assert await panel.check_code("9999") is None
    assert _user_scans(fake) == 1


async def _refresh_raises(panel: DMPPanel, fake: FakePanel) -> None:
    # A refused refresh is an error, never "not found".
    fake.script("?P=0000", "--")
    with pytest.raises(DMPCommandRejectedError):
        await panel.check_code(TEST_USER.code)


async def _concurrent_refresh_no_empty_window(panel: DMPPanel, fake: FakePanel) -> None:
    # A refresh in flight never empties the cache: a cached reader gets the old entry before and after the
    # refresh fails.
    old = await panel.check_code(TEST_USER.code)
    fake.hold()
    refresh = asyncio.create_task(panel.check_code("9999"))
    async with asyncio.timeout(5):
        while _user_scans(fake) < 2:  # noqa: ASYNC110 - the fake records on its own thread
            await asyncio.sleep(0.01)
    assert await panel.check_code(TEST_USER.code, refresh_if_missing=False) is old
    with pytest.raises(DMPTimeoutError):
        await refresh
    assert await panel.check_code(TEST_USER.code, refresh_if_missing=False) is old


async def _every_read_invalidated(panel: DMPPanel, fake: FakePanel) -> None:
    # A write that lands during every read of the users (each one drops the cache) makes the lookup an error after
    # a bounded number of reads, never "not found".
    read = panel.get_user_codes

    async def read_then_write() -> list[UserCode]:
        users = await read()
        panel._drop_user_cache()
        return users

    setattr(panel, "get_user_codes", read_then_write)  # noqa: B010 - an instance override of a method
    with pytest.raises(DMPInvalidResponseError, match="user cache"):
        await panel.check_code(TEST_USER.code)
    assert _user_scans(fake) == 3


def _identity_reads(fake: FakePanel) -> int:
    return sum(frame[6:-1] == b"? " for frame in fake.requests)


async def _disconnect_clears_cache(panel: DMPPanel, fake: FakePanel) -> None:
    # A cached code does not outlive its connection: after disconnect() the lookup needs the panel again.
    assert await panel.check_code(TEST_USER.code) == TEST_USER
    await panel.disconnect()
    with pytest.raises(DMPConnectionError):
        await panel.check_code(TEST_USER.code, refresh_if_missing=False)
    assert _user_scans(fake) == 1


async def _reconnect_window_no_stale_seed(panel: DMPPanel, fake: FakePanel) -> None:
    # After a drop, a read while the new connect() is still reading the identity neither answers from the old
    # cache nor decodes rows with the old connection's seed inputs.
    assert await panel.check_code(TEST_USER.code) == TEST_USER
    fake.drop()
    async with asyncio.timeout(5):
        while panel.is_connected:  # noqa: ASYNC110 - the session's reader sees the drop
            await asyncio.sleep(0.01)
    fake.delay("? ", 0.2)
    before = _identity_reads(fake)
    reconnect = asyncio.create_task(panel.connect(fake.host, fake.scenario.account, fake.scenario.key))
    async with asyncio.timeout(5):
        while _identity_reads(fake) == before:  # noqa: ASYNC110 - the fake records on its own thread
            await asyncio.sleep(0.01)
    with pytest.raises(DMPConnectionError):
        await panel.check_code(TEST_USER.code, refresh_if_missing=False)
    with pytest.raises(DMPConnectionError):
        await panel.get_user_profiles()
    await reconnect
    assert _user_scans(fake) == 1
    assert not any(frame[6:-1].startswith(b"?U") for frame in fake.requests)


async def _disconnect_during_refresh(panel: DMPPanel, fake: FakePanel) -> None:
    # A refresh whose last ?P= page is answered while disconnect() logs out does not refill the emptied cache.
    fake.delay("?P=0002", 0.15)
    check = asyncio.create_task(panel.check_code(TEST_USER.code))
    async with asyncio.timeout(5):
        while not any(frame[6:-1] == b"?P=0002" for frame in fake.requests):  # noqa: ASYNC110 - fake's own thread
            await asyncio.sleep(0.01)
    await panel.disconnect()
    with pytest.raises(DMPConnectionError):
        await check
    with pytest.raises(DMPConnectionError):
        await panel.check_code(TEST_USER.code, refresh_if_missing=False)


async def _superseded_connect_installs_nothing(panel: DMPPanel, fake: FakePanel) -> None:
    # A connect() overtaken by disconnect() and a new connect() fails and leaves the new one unready until its own
    # identity read ends, so no user row is read with the superseded connection's seed inputs.
    await panel.disconnect()
    fake.delay("?ZX1", 0.2)
    before = sum(frame[6:-1] == b"?ZX1" for frame in fake.requests)
    first = asyncio.create_task(panel.connect(fake.host, fake.scenario.account, fake.scenario.key))
    async with asyncio.timeout(5):
        while sum(frame[6:-1] == b"?ZX1" for frame in fake.requests) == before:  # noqa: ASYNC110 - fake's thread
            await asyncio.sleep(0.01)
    fake.delay("? ", 0.25)
    closing = asyncio.create_task(panel.disconnect())
    async with asyncio.timeout(5):
        while panel.is_connected:  # noqa: ASYNC110 - disconnect() runs in its own task
            await asyncio.sleep(0)
    second = asyncio.create_task(panel.connect(fake.host, fake.scenario.account, fake.scenario.key))
    with pytest.raises(DMPConnectionError):
        await first
    with pytest.raises(DMPConnectionError):
        await panel.check_code(TEST_USER.code, refresh_if_missing=False)
    await second
    await closing
    assert await panel.check_code(TEST_USER.code) == TEST_USER


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(_refresh_hit, id="refresh-hit"),
        pytest.param(_cold_miss_one_scan, id="cold-miss-one-scan"),
        pytest.param(_superseded_connect_installs_nothing, id="superseded-connect-installs-nothing"),
        pytest.param(_disconnect_clears_cache, id="disconnect-clears-cache"),
        pytest.param(_reconnect_window_no_stale_seed, id="reconnect-window-no-stale-seed"),
        pytest.param(_disconnect_during_refresh, id="disconnect-during-refresh"),
        pytest.param(_miss_no_refresh, id="miss-no-refresh"),
        pytest.param(_refresh_raises, id="refresh-raises"),
        pytest.param(_every_read_invalidated, id="every-read-invalidated"),
        pytest.param(_concurrent_refresh_no_empty_window, id="concurrent-refresh-no-empty-window"),
    ],
)
async def test_check_code(
    make_fake_panel: Callable[..., FakePanel],
    rate_limit_off: None,
    row: Callable[[DMPPanel, FakePanel], Awaitable[None]],
) -> None:
    del rate_limit_off
    fake = make_fake_panel()
    panel = DMPPanel(port=fake.port, timeout=0.3)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
    try:
        await row(panel, fake)
    finally:
        await panel.disconnect()


async def test_get_user_codes_disconnect_mid_walk_raises(connected_panel: DMPPanel) -> None:
    # ?P=<NNNN>: a disconnect() while a page is in flight fails the walk; the pages read so far never pass
    # for the whole user set (check_code would cache it).
    walk = asyncio.create_task(connected_panel.get_user_codes())
    await asyncio.sleep(0)  # the walk sends ?P=0000 and waits for its reply
    await connected_panel.disconnect()
    with pytest.raises(DMPConnectionError):
        await walk
