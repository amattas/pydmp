"""Integration-flavored panel behaviors: keepalive lifecycle, status-server
attach/detach, check_code caching paths, and paginated fetch loops."""

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from pydmp.const.events import DMPEventType
from pydmp.panel import DMPPanel
from pydmp.profile import UserProfile
from pydmp.protocol import (
    UserCodesResponse,
    UserProfilesResponse,
)
from pydmp.status_server import S3Message
from pydmp.user import UserCode as ProtoUserCode
from pydmp.wire.spec import Request
from tests.fakes import cast_protocol, cast_transport, make_user_code


class _DummyProtocol:
    account_number = "    1"

    def decode_response(self, data: bytes) -> None:
        del data
        return None


class _DummyTransport:
    def __init__(self) -> None:
        self.is_connected = True
        self.sent: list[bytes] = []

    async def send_and_receive(self, data: bytes) -> bytes:
        self.sent.append(bytes(data))
        return b""  # no response expected


async def test_keepalive_start_stop() -> None:
    # Starting twice leaves one live loop, so exactly one keep-alive goes out
    # inside the first (clamped 1 s) interval; stop clears the task.
    p = DMPPanel()
    p._protocol = cast_protocol(_DummyProtocol())
    conn = _DummyTransport()
    p._connection = cast_transport(conn)

    await p.start_keepalive(interval=0.01)
    await p.start_keepalive(interval=0.01)
    await asyncio.sleep(0.05)
    assert conn.sent == [b"@    1!H\r"]

    await p.stop_keepalive()
    assert p._keepalive_task is None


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

    monkeypatch.setattr("pydmp.panel.parse_s3_message", lambda msg: _Evt())

    s = Srv()
    p.attach_status_server(s)
    p.attach_status_server(s)  # idempotent
    assert len(s._cbs) == 1
    # Trigger the callback the server itself holds
    for cb in list(s._cbs):
        await cb(S3Message("1", "Zc", None, [], ""))
    assert refreshed["count"] == 1

    # Detach unknown does nothing
    p.detach_status_server(object())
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


def _uc(num: str) -> ProtoUserCode:
    return ProtoUserCode(
        number=num,
        code="1234",
        pin="",
        profiles=("001", "002", "003", "004"),
        temp_date="010125",
        exp_date="0900",
        name=f"U{num}",
    )


def _prof(num: str) -> UserProfile:
    return UserProfile(
        number=num,
        areas_mask="C3000000",
        access_areas_mask="C3000000",
        output_group="001",
        menu_options="MENUOPTS",
        rearm_delay="005",
        name=f"P{num}",
    )


def _page(panel_method: str, number: str | None) -> UserCodesResponse | UserProfilesResponse:
    """One reply page: a single row ``number``, or no row when ``None``; ``----`` fills every reply."""
    if panel_method == "get_user_codes":
        return UserCodesResponse(users=[_uc(number)] if number else [], has_more=True, last_number=number)
    return UserProfilesResponse(profiles=[_prof(number)] if number else [], has_more=True, last_number=number)


@pytest.mark.parametrize(
    ("panel_method", "pages", "sent"),
    [
        # "?P=<NNNN>" / "?U<NNN>": loop ?P=<last+1> / ?U<last+1> until a reply has no row.
        pytest.param("get_user_codes", ["001", "002", None], ["?P=0000", "?P=0002", "?P=0003"], id="user_codes"),
        pytest.param("get_user_profiles", ["001", "002", None], ["?U000", "?U002", "?U003"], id="user_profiles"),
        # ... or last = 9999 (users) / last >= 100 (profiles), so a page ending at 99 still asks for 100.
        pytest.param("get_user_codes", ["9998", "9999"], ["?P=0000", "?P=9999"], id="codes-last-9999"),
        pytest.param("get_user_profiles", ["099", "100"], ["?U000", "?U100"], id="profiles-last-99"),
        # A page number below the page start (corrupt or hostile reply) ends the scan cleanly.
        pytest.param("get_user_codes", ["-05"], ["?P=0000"], id="codes-negative-last"),
        pytest.param("get_user_profiles", ["-05"], ["?U000"], id="profiles-negative-last"),
    ],
)
async def test_get_user_codes_and_profiles_pagination(
    monkeypatch: pytest.MonkeyPatch, panel_method: str, pages: list[str | None], sent: list[str]
) -> None:
    # Merge of test_panel_commands.py::test_get_user_codes_pagination and
    # test_panel_send_sequences.py::test_get_user_profiles_pagination:
    # the paging loop, parameterized over entity type and page numbers.
    p = DMPPanel()

    class _Conn:
        is_connected = True

    p._connection = cast_transport(_Conn())
    replies = [_page(panel_method, number) for number in pages]
    bodies: list[str] = []

    async def fake_send(self: DMPPanel, request: Request) -> UserCodesResponse | UserProfilesResponse:
        del self
        bodies.append(request.body)
        return replies[min(len(bodies), len(replies)) - 1]

    monkeypatch.setattr(DMPPanel, "_send_command", fake_send)
    results = await getattr(p, panel_method)()
    assert bodies == sent
    assert [r.number for r in results] == [number for number in pages if number]
