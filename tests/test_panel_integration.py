"""Integration-flavored panel behaviors: keepalive lifecycle, status-server
attach/detach, check_code caching paths, and paginated fetch loops."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import cast

import pytest

from pydmp.const.commands import DMPCommand
from pydmp.const.events import DMPEventType
from pydmp.panel import DMPPanel
from pydmp.profile import UserProfile
from pydmp.protocol import (
    UserCodesResponse,
    UserProfilesResponse,
)
from pydmp.status_server import S3Message
from pydmp.user import UserCode as ProtoUserCode
from tests.fakes import cast_protocol, cast_transport, make_user_code


class _DummyProtocol:
    def encode_command(self, cmd: str, **kwargs: object) -> bytes:
        del kwargs
        return b"KA" if cmd == DMPCommand.KEEP_ALIVE.value else b"X"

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
    # Starting twice leaves one live loop (the first task is cancelled, nothing
    # raises), the loop sends keep-alives, and stop clears the task.
    p = DMPPanel()
    p._protocol = cast_protocol(_DummyProtocol())
    conn = _DummyTransport()
    p._connection = cast_transport(conn)

    await p.start_keepalive(interval=0.01)
    first = p._keepalive_task
    await p.start_keepalive(interval=0.01)
    assert first is not None
    assert first.cancelled()
    assert p._keepalive_task is not None
    assert not p._keepalive_task.done()
    await asyncio.sleep(0.05)

    # ensure at least one KA went out
    assert len(conn.sent) >= 1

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
            self._cbs: list[Callable[[S3Message], Awaitable[None] | None]] = []

        def register_callback(
            self, cb: Callable[[S3Message], Awaitable[None] | None]
        ) -> None:
            self._cbs.append(cb)

        def remove_callback(
            self, cb: Callable[[S3Message], Awaitable[None] | None]
        ) -> None:
            if cb in self._cbs:
                self._cbs.remove(cb)

    class _Evt:
        category = DMPEventType.USER_CODES

    monkeypatch.setattr("pydmp.panel.parse_s3_message", lambda msg: _Evt())

    s = Srv()
    p.attach_status_server(s)
    p.attach_status_server(s)  # idempotent
    # Trigger callback
    for cb in list(p._status_callbacks.values()):
        await cb(S3Message("1", "Zc", None, [], ""))
    assert refreshed["count"] == 1

    # Detach unknown does nothing
    p.detach_status_server(object())
    # Detach registered
    p.detach_status_server(s)
    assert not p._status_callbacks


@pytest.mark.parametrize(
    ("refresh", "expected"),
    [
        pytest.param("loads", "0001", id="refresh-hit"),
        pytest.param("off", None, id="miss-no-refresh"),
        pytest.param("raises", None, id="refresh-raises"),
    ],
)
async def test_check_code(
    monkeypatch: pytest.MonkeyPatch, refresh: str, expected: str | None
) -> None:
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

    got = await p.check_code(
        "1234", include_pin=True, refresh_if_missing=refresh != "off"
    )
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


@pytest.mark.parametrize(
    ("panel_method", "make_page", "response_cls"),
    [
        ("get_user_codes", lambda n: [_uc(n)], UserCodesResponse),
        ("get_user_profiles", lambda n: [_prof(n)], UserProfilesResponse),
    ],
    ids=["user_codes", "user_profiles"],
)
async def test_get_user_codes_and_profiles_pagination(
    monkeypatch: pytest.MonkeyPatch,
    panel_method: str,
    make_page: Callable[[str], list[ProtoUserCode] | list[UserProfile]],
    response_cls: type[UserCodesResponse] | type[UserProfilesResponse],
) -> None:
    # Merge of test_panel_commands.py::test_get_user_codes_pagination and
    # test_panel_send_sequences.py::test_get_user_profiles_pagination:
    # identical two-page pagination loop, parameterized over entity type.
    p = DMPPanel()

    class _Conn:
        is_connected = True

    p._connection = cast_transport(_Conn())

    if response_cls is UserCodesResponse:
        user_page = cast(Callable[[str], list[ProtoUserCode]], make_page)
        pages: list[UserCodesResponse | UserProfilesResponse] = [
            UserCodesResponse(users=user_page("001"), has_more=True, last_number="001"),
            UserCodesResponse(
                users=user_page("002"), has_more=False, last_number="002"
            ),
        ]
    else:
        profile_page = cast(Callable[[str], list[UserProfile]], make_page)
        pages = [
            UserProfilesResponse(
                profiles=profile_page("001"), has_more=True, last_number="001"
            ),
            UserProfilesResponse(
                profiles=profile_page("002"), has_more=False, last_number="002"
            ),
        ]
    state = {"i": 0}

    async def fake_send(
        self: DMPPanel, command: str, **kwargs: object
    ) -> UserCodesResponse | UserProfilesResponse:
        del self, command, kwargs
        i = state["i"]
        state["i"] = min(i + 1, len(pages) - 1)
        return pages[i]

    monkeypatch.setattr(DMPPanel, "_send_command", fake_send)
    results = await getattr(p, panel_method)()
    assert [r.number for r in results] == ["001", "002"]
