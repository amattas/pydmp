"""Integration-flavored panel behaviors: keepalive lifecycle, status-server
attach/detach, check_code caching paths, and paginated fetch loops."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pydmp.const.events import DMPEventType
from pydmp.crypto import DMPCrypto
from pydmp.exceptions import DMPSessionExpiredError, DMPTimeoutError
from pydmp.panel import DMPPanel
from pydmp.session.keepalive import KeepAlive
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer
from pydmp.status_server import S3Message
from tests.fakes import ManualClock, make_user_code

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp.testing import FakePanel
    from pydmp.user import UserCode as ProtoUserCode


async def test_keepalive_start_stop(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    # Starting twice leaves one live loop, so exactly one keep-alive goes out
    # inside the first (clamped 1 s) interval; stop clears the task.
    await connected_panel.start_keepalive(interval=0.01)
    await connected_panel.start_keepalive(interval=0.01)
    await asyncio.sleep(0.05)
    assert fake_panel.requests[1:] == (b"@    1!H\r",)

    await connected_panel.stop_keepalive()
    assert connected_panel._keepalive_task is None


def _keep_alives(fake: FakePanel) -> int:
    return sum(frame[6:-1] == b"!H" for frame in fake.requests)


@pytest.mark.parametrize(
    ("setup", "lost", "sent"),
    [
        pytest.param((), None, 3, id="ok"),
        pytest.param(("--", "--", "*H", "--", "--", "--"), DMPTimeoutError, 6, id="miss-count-and-reset"),
        pytest.param("hold", DMPTimeoutError, 3, id="silence"),
        pytest.param("expire_session", DMPSessionExpiredError, 1, id="unsolicited-+V"),
    ],
)
async def test_keepalive_reply_handling(
    fake_panel: FakePanel, *, setup: tuple[str, ...] | str, lost: type[Exception] | None, sent: int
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

    clock = ManualClock(step=0.25)
    keep_alive = KeepAlive(session, interval=10.0, on_lost=on_lost, clock=clock)
    if isinstance(setup, tuple):
        for reply in setup:
            fake_panel.script("!H", reply)
    keep_alive.start()
    if setup in {"hold", "expire_session"}:
        while not _keep_alives(fake_panel):  # noqa: ASYNC110 - the fake records requests on its own thread
            await asyncio.sleep(0.01)
        getattr(fake_panel, str(setup))()
    if lost is None:
        while _keep_alives(fake_panel) < sent:  # noqa: ASYNC110 - the fake records requests on its own thread
            await asyncio.sleep(0.01)
    else:
        await asyncio.wait_for(done.wait(), timeout=5)
    await keep_alive.stop()
    await keep_alive.stop()
    await asyncio.sleep(0.05)
    assert [type(exc) for exc in reported] == ([] if lost is None else [lost])
    assert (_keep_alives(fake_panel) >= sent) if lost is None else (_keep_alives(fake_panel) == sent)
    assert set(clock.sleeps) <= {10.0 - clock.step}  # send to send: the sleep is the interval minus the round trip
    assert session.is_connected
    await session.close()


async def test_attach_detach_status_server(monkeypatch: pytest.MonkeyPatch) -> None:
    # Merge of test_panel_more.py::test_attach_status_server_idempotence_and_detach_unknown
    # and test_panel_status_server_integration.py::test_attach_detach_status_server:
    # idempotent attach, unknown detach no-op, callback fires and triggers
    # _refresh_user_cache.
    p = DMPPanel()
    refreshed = {"count": 0}

    async def refresh() -> None:
        refreshed["count"] += 1

    monkeypatch.setattr(p, "_refresh_user_cache", refresh)

    class Srv:
        def __init__(self) -> None:
            self._cbs: list[Callable[[S3Message], Awaitable[None]]] = []

        def register_callback(self, cb: Callable[[S3Message], Awaitable[None]]) -> None:
            self._cbs.append(cb)

        def remove_callback(self, cb: Callable[[S3Message], Awaitable[None]]) -> None:
            if cb in self._cbs:
                self._cbs.remove(cb)

    class _Evt:
        category = DMPEventType.USER_CODES

    monkeypatch.setattr("pydmp.panel.events.parse_s3_message", lambda msg: _Evt())

    s = Srv()
    p.attach_status_server(s)
    p.attach_status_server(s)  # idempotent
    assert len(s._cbs) == 1
    # Trigger the callback the server itself holds
    for cb in list(s._cbs):
        await cb(S3Message("1", "Zc", None, [], ""))
    assert refreshed["count"] == 1

    # Detach unknown does nothing
    p.detach_status_server(Srv())
    # Detach registered
    p.detach_status_server(s)
    assert s._cbs == []
    assert not p._status_callbacks


@pytest.mark.parametrize(
    ("refresh", "expected"),
    [
        pytest.param("loads", "0001", id="refresh-hit"),
        pytest.param("off", None, id="miss-no-refresh"),
        pytest.param("raises", None, id="refresh-raises"),
    ],
)
async def test_check_code(monkeypatch: pytest.MonkeyPatch, refresh: str, expected: str | None) -> None:
    # Empty cache: a refresh that loads the code finds it; a miss with
    # refresh_if_missing=False resolves to None even though a second refresh
    # would find the code; a refresh that raises resolves to None.
    p = DMPPanel()
    p._user_cache_by_code = {}
    p._user_cache_by_pin = {}
    calls = 0

    async def fake_refresh() -> None:
        nonlocal calls
        calls += 1
        if refresh == "raises":
            raise RuntimeError("boom")
        if refresh == "loads" or calls > 1:
            u = make_user_code(code="1234", pin="1111")
            p._user_cache_by_code = {"1234": u}
            p._user_cache_by_pin = {"1111": u}

    monkeypatch.setattr(p, "_refresh_user_cache", fake_refresh)

    got = await p.check_code("1234", include_pin=True, refresh_if_missing=refresh != "off")
    assert (got.number if got else None) == expected


async def test_check_code_cached_short_circuit_during_concurrent_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # test_panel_more.py::test_refresh_user_cache_no_empty_window (PYDMP-006):
    # a concurrent refresh must never expose an emptied cache to check_code;
    # a cached reader short-circuits to the old entry until the atomic swap.
    p = DMPPanel()
    old = make_user_code()
    new = make_user_code()
    p._user_cache_by_code = {"1234": old}
    p._user_cache_by_pin = {}

    gate = asyncio.Event()

    async def slow_get_user_codes() -> list[ProtoUserCode]:
        # Mid-refresh the live cache must still expose the old entry
        # (no clear-then-repopulate window).
        assert p._user_cache_by_code.get("1234") is old
        await gate.wait()
        return [new]

    monkeypatch.setattr(p, "get_user_codes", slow_get_user_codes)

    task = asyncio.create_task(p._refresh_user_cache())
    await asyncio.sleep(0)  # let refresh reach the await inside get_user_codes

    # Concurrent reader during the refresh window still resolves the code
    # (cached short-circuit path; no refresh triggered).
    got = await p.check_code("1234", refresh_if_missing=False)
    assert got is old

    gate.set()
    await task
    assert p._user_cache_by_code["1234"] is new


def _user_row(number: str) -> str:
    # ?P= row: number, code, PIN, four profiles, expiration date, "----", name (obfuscated per row).
    plain = number + "1234FFFFFF00" + "1111FF" + "001002003004" + "010122" + "0900" + f"U{number}"
    return DMPCrypto(1, "ABCD1234").encrypt_string(plain)


def _profile_row(number: str) -> str:
    return number + "C3000000" + "C3000000" + "001" + "MENUOPTS" + " " * 16 + "005" + f"P{number}"


@pytest.mark.parametrize(
    ("panel_method", "page", "numbers", "requests"),
    [
        ("get_user_codes", ("*P=", _user_row), ("0001", "0002"), (b"?P=0000", b"?P=0002", b"?P=0003")),
        ("get_user_profiles", ("*U", _profile_row), ("001", "002"), (b"?U000", b"?U002", b"?U003")),
    ],
    ids=["user_codes", "user_profiles"],
)
async def test_get_user_codes_and_profiles_pagination(
    fake_panel: FakePanel,
    connected_panel: DMPPanel,
    *,
    panel_method: str,
    page: tuple[str, Callable[[str], str]],
    numbers: tuple[str, str],
    requests: tuple[bytes, ...],
) -> None:
    # Two pages of one row each, then a page without rows ends the loop.
    root, row = page
    for request, number in zip(requests, numbers, strict=False):
        fake_panel.script(request.decode(), root + row(number) + "\x1e----")
    fake_panel.script(requests[-1].decode(), root + "----")
    results = await getattr(connected_panel, panel_method)()
    assert [r.number for r in results] == list(numbers)
    assert [r[6:-1] for r in fake_panel.requests[1:]] == list(requests)
