"""Integration-flavored panel behaviors: keepalive lifecycle, status-server
attach/detach, check_code caching paths, and paginated fetch loops."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

import pytest

from pydmp.const.events import DMPEventType
from pydmp.crypto import DMPCrypto
from pydmp.exceptions import DMPConnectionError
from pydmp.panel import DMPPanel
from pydmp.status_server import S3Message
from tests.fakes import make_user_code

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
    # ?P= row, v191+ layout: number, code and PIN (unused digits F), four profiles, expiration date,
    # "----", active/flags, start date, name (obfuscated per row).
    plain = number + "1234FFFFFFFF" + "1111FF" + "001002003004" + "010122" + "----" + "YNN" + "000000" + f"U{number}"
    return DMPCrypto(1, "ABCD1234").encrypt_string(plain)


def _profile_row(number: str) -> str:
    return number + "C3000000" + "C3000000" + "001" + "MENUOPTS" + " " * 16 + "005" + f"P{number}"


_USERS: Final = ("get_user_codes", "*P=", _user_row)
_PROFILES: Final = ("get_user_profiles", "*U", _profile_row)


@pytest.mark.parametrize(
    ("method", "pages"),
    [
        pytest.param(
            _USERS,
            (("?P=0000", ("0001",)), ("?P=0002", ("0002",)), ("?P=0003", ())),
            id="user_codes: empty page ends",
        ),
        pytest.param(
            _PROFILES,
            (("?U000", ("001",)), ("?U002", ("002",)), ("?U003", ())),
            id="user_profiles: empty page ends",
        ),
        pytest.param(
            _PROFILES,
            (("?U000", ("099",)), ("?U100", ("100",))),
            id="user_profiles: 100 is the last",
        ),
        pytest.param(
            _USERS,
            (("?P=0000", ("9998",)), ("?P=9999", ("9999",))),
            id="user_codes: 9999 is the last",
        ),
        pytest.param(
            _USERS,
            (("?P=0000", ("0050",)), ("?P=0051", ("0010",))),
            id="user_codes: backwards page ends",
        ),
        pytest.param(
            _PROFILES,
            (("?U000", ("0\xb21",)),),
            id="user_profiles: non-ASCII digit ends",
        ),
    ],
)
async def test_get_user_codes_and_profiles_pagination(
    fake_panel: FakePanel,
    connected_panel: DMPPanel,
    *,
    method: tuple[str, str, Callable[[str], str]],
    pages: tuple[tuple[str, tuple[str, ...]], ...],
) -> None:
    # ?P=<NNNN> / ?U<NNN>: re-send ?P=<last+1> / ?U<last+1> until a page has no rows, the last number is
    # at the top of the range (profiles 000-100), or (a corrupt reply) the page ends below its start.
    panel_method, root, row = method
    for request, numbers in pages:
        fake_panel.script(request, root + "".join(row(number) + "\x1e" for number in numbers) + "----")
    results = await getattr(connected_panel, panel_method)()
    assert [r.number for r in results] == [number for _, numbers in pages for number in numbers]
    assert [r[6:-1].decode() for r in fake_panel.requests[1:]] == [request for request, _ in pages]


async def test_get_user_codes_disconnect_mid_walk_raises(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    # ?P=<NNNN>: a disconnect() while a page is in flight fails the walk; the pages read so far never pass
    # for the whole user set (check_code would cache it).
    fake_panel.script("?P=0000", "*P=" + _user_row("0001") + "\x1e----")
    walk = asyncio.create_task(connected_panel.get_user_codes())
    await asyncio.sleep(0)  # the walk sends ?P=0000 and waits for its reply
    await connected_panel.disconnect()
    with pytest.raises(DMPConnectionError):
        await walk
