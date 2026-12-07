"""Connect/disconnect/reconnect-guard tests (PYDMP-001)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pydmp import DMPTransportSync
from pydmp.exceptions import (
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
    DMPSessionExpiredError,
)
from pydmp.panel import DMPPanel
from tests.fakes import wait_until

if TYPE_CHECKING:
    from pydmp.testing import FakePanel


def _delay(monkeypatch: pytest.MonkeyPatch, method: str, seconds: float) -> None:
    """Make every call of the ``Session`` coroutine ``method`` wait ``seconds`` first."""
    from pydmp.session.session import Session

    now = getattr(Session, method)

    async def late(self: Session, *args: object, **kwargs: object) -> None:
        await asyncio.sleep(seconds)
        await now(self, *args, **kwargs)

    monkeypatch.setattr(Session, method, late)


async def _start_slow_disconnect(
    p: DMPPanel, fake_panel: FakePanel, monkeypatch: pytest.MonkeyPatch, *, step: str, seen: list[Exception]
) -> asyncio.Task[None] | None:
    """Start a disconnect that stays pending in ``step`` and return once it has swapped the session out.

    ``"logout"``: an explicit ``disconnect()`` awaits a slow ``!V0`` (its task is returned). ``"close"``: the
    keep-alive fails and its own disconnect awaits a slow socket close.
    """
    _delay(monkeypatch, step, 0.2)
    pending = None
    if step == "logout":
        pending = asyncio.create_task(p.disconnect())
    else:
        fake_panel.script("!H", "+V")
        await p.start_keepalive(1.0, on_disconnect=seen.append)
    async with asyncio.timeout(2):
        while p._session is not None:  # noqa: ASYNC110 - waits until the disconnect swaps the session out
            await asyncio.sleep(0.01)
    return pending


async def _cancel_logout(p: DMPPanel, fake_panel: FakePanel, *, paced: bool) -> tuple[bool, bool]:
    """Cancel a ``disconnect()`` in its logout; return (old session still connected, ``!V0`` sent).

    Unpaced: ``!V0`` is sent and never answered. Paced: ``!V0`` still waits on the pacer when cancelled.
    """
    old = p._session
    assert old is not None
    task = asyncio.create_task(p.disconnect())
    if paced:
        await asyncio.sleep(0.05)
    else:
        fake_panel.script("!V0")  # no answer
        await asyncio.to_thread(wait_until, lambda: b"@    1!V0\r" in fake_panel.requests)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return old.is_connected, b"@    1!V0\r" in fake_panel.requests


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    "path",
    [
        "disconnect-first",
        "reconnect-direct",
        "reconnect-keepalive",
        "reconnect-during-logout",
        "reconnect-during-close",
        "logout-cancelled",
        "logout-paced-cancelled",
    ],
)
async def test_disconnect_releases_guard_after_socket_drop(
    fake_panel: FakePanel, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    # PYDMP-001: an unexpected socket drop must not permanently block reconnecting the same
    # instance: disconnect() swallows the failing !V0 send and still releases the registration,
    # and connect() directly after a drop (seen by a failing command) is not blocked by its own
    # registration. "reconnect-keepalive": a keep-alive of the dropped session that ticks while the
    # reconnect is still opening must neither tear the new session down nor notify. A reconnect that
    # lands while a disconnect still awaits (a slow !V0, or the keep-alive's own disconnect closing the
    # socket) keeps its guard entry, and the keep-alive does not report the newer session as disconnected.
    # "logout-cancelled": a disconnect cancelled while !V0 waits for its reply (a sync close() bound)
    # still releases the registration and closes the socket. "logout-paced-cancelled": cancelled while
    # !V0 still waits on the pacer (never sent), the old session's socket is closed all the same.
    import pydmp.panel.core as panel_mod
    import pydmp.session.transport as transport_mod

    p = DMPPanel(port=fake_panel.port)
    if path == "logout-paced-cancelled":
        monkeypatch.setattr(transport_mod, "RATE_LIMIT_SECONDS", 1.0)  # read when the session opens
    await p.connect(fake_panel.host, "1", "ABCD1234")
    monkeypatch.setattr(transport_mod, "RATE_LIMIT_SECONDS", 0)  # the reconnect is not paced
    key = (fake_panel.host, fake_panel.port, "1")
    assert key in panel_mod._ACTIVE_CONNECTIONS

    seen: list[Exception] = []
    if path == "reconnect-keepalive":
        await p.start_keepalive(1.0, on_disconnect=seen.append)
        p._keepalive_interval = 0.2
        while b"@    1!H\r" not in fake_panel.requests:  # noqa: ASYNC110 - polls the fake's request log
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # the *H is read; the loop sleeps
        _delay(monkeypatch, "open", 0.5)
    pending = None
    if path.startswith("logout-"):
        old_connected, sent = await _cancel_logout(p, fake_panel, paced=path == "logout-paced-cancelled")
        assert (key in panel_mod._ACTIVE_CONNECTIONS, old_connected, sent) == (False, False, path == "logout-cancelled")
    elif path.startswith("reconnect-during-"):
        pending = await _start_slow_disconnect(
            p, fake_panel, monkeypatch, step=path.removeprefix("reconnect-during-"), seen=seen
        )
    else:
        fake_panel.drop()
    if path == "disconnect-first":
        await p.disconnect()
        assert key not in panel_mod._ACTIVE_CONNECTIONS
    elif path in ("reconnect-direct", "reconnect-keepalive"):
        with pytest.raises(DMPConnectionError):
            await p.sensor_reset()
    assert not p.is_connected

    await p.connect(fake_panel.host, "1", "ABCD1234")
    await asyncio.sleep(0.3)  # past any keep-alive tick or pending disconnect of the old session
    if pending is not None:
        await pending
    assert (p.is_connected, key in panel_mod._ACTIVE_CONNECTIONS, seen) == (True, True, [])
    await p.disconnect()
    assert key not in panel_mod._ACTIVE_CONNECTIONS


@pytest.mark.usefixtures("rate_limit_off")
async def test_disconnect_while_connecting_leaves_nothing_open(
    fake_panel: FakePanel, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A disconnect() during the TCP open wins: connect() fails without sending !V2 and leaves neither a
    # socket nor a guard entry behind, so the next connect() logs in.
    import pydmp.panel.core as panel_mod

    _delay(monkeypatch, "open", 0.2)
    p = DMPPanel(port=fake_panel.port)
    connecting = asyncio.create_task(p.connect(fake_panel.host, "1", "ABCD1234"))
    await asyncio.sleep(0.05)
    await p.disconnect()
    with pytest.raises(DMPConnectionError):
        await connecting
    assert not p.is_connected
    assert (fake_panel.host, fake_panel.port, "1") not in panel_mod._ACTIVE_CONNECTIONS
    await p.connect(fake_panel.host, "1", "ABCD1234")
    assert fake_panel.requests == (b"@    1!V2ABCD1234\r",)
    await p.disconnect()


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("reply", "cause"),
    [
        pytest.param("--", DMPCommandRejectedError, id="-- (generic reject)"),
        pytest.param("+V", DMPSessionExpiredError, id="+V (session reset)"),
        pytest.param("+VX", DMPInvalidResponseError, id="+VX (undecodable banner)"),
    ],
)
async def test_connect_closes_on_unexpected_login_reply(
    fake_panel: FakePanel, reply: str, cause: type[Exception]
) -> None:
    # Login !V2: a reply that is not a login reply fails the connect as a connection error, leaves no
    # half-open session or guard entry behind, and a retry logs in again.
    import pydmp.panel.core as panel_mod

    panel = DMPPanel(port=fake_panel.port)
    fake_panel.script("!V2ABCD1234", reply)
    with pytest.raises(DMPConnectionError) as caught:
        await panel.connect(fake_panel.host, "1", "ABCD1234")
    assert type(caught.value.__cause__ or caught.value) is cause
    assert not panel.is_connected
    assert (fake_panel.host, fake_panel.port, "1") not in panel_mod._ACTIVE_CONNECTIONS

    await panel.connect(fake_panel.host, "1", "ABCD1234")
    assert panel.is_connected
    assert fake_panel.requests == (b"@    1!V2ABCD1234\r",) * 2
    await panel.disconnect()


@pytest.mark.usefixtures("rate_limit_off")
async def test_second_live_instance_same_key_rejected(fake_panel: FakePanel) -> None:
    # PYDMP-001: a genuinely different live panel with the same (host, port,
    # account) is still rejected.
    p1 = DMPPanel(port=fake_panel.port)
    await p1.connect(fake_panel.host, "1", "ABCD1234")
    try:
        p2 = DMPPanel(port=fake_panel.port)
        with pytest.raises(DMPConnectionError):
            await p2.connect(fake_panel.host, "1", "ABCD1234")
    finally:
        await p1.disconnect()


@pytest.mark.parametrize(
    ("sync", "account", "remote_key"),
    [
        pytest.param(False, "1", "ABCD1234\n", id="async: trailing LF"),
        pytest.param(True, "1", "ABCDÄ234", id="sync: non-ASCII"),
        # Framing: AAAAA is 1-5 digits; int() alone would accept a sign or an underscore.
        pytest.param(False, "+1", "ABCD1234", id="async: signed account"),
        pytest.param(True, "1_0", "ABCD1234", id="sync: underscore account"),
    ],
)
async def test_connect_rejects_unframeable_login_before_opening_socket(
    fake_panel: FakePanel, *, sync: bool, account: str, remote_key: str
) -> None:
    # Framing/Request: a login that cannot form a valid !V2 frame fails before any socket opens.
    panel = DMPPanel(port=fake_panel.port)
    if sync:
        with pytest.raises(DMPInvalidParameterError):
            DMPTransportSync(fake_panel.host, account, remote_key, port=fake_panel.port)
    else:
        with pytest.raises(DMPInvalidParameterError):
            await panel.connect(fake_panel.host, account, remote_key)
    assert not panel.is_connected
    await asyncio.sleep(0.05)
    assert fake_panel.requests == ()


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("mode", ["sync", "async", "none", "raising", "desync"])
async def test_keepalive_failure_disconnects_and_notifies(fake_panel: FakePanel, mode: str) -> None:
    # A failed keep-alive send must drop the connection (is_connected False,
    # guard released), notify the optional callback (sync or async; callback
    # errors are swallowed) and end the loop. "desync": another request closes the
    # session while the loop sleeps; the next keep-alive still disconnects and notifies.
    import pydmp.panel.core as panel_mod

    p = DMPPanel(port=fake_panel.port)
    await p.connect(fake_panel.host, "1", "ABCD1234")
    key = (fake_panel.host, fake_panel.port, "1")

    seen: list[Exception] = []

    def record(exc: Exception) -> None:
        seen.append(exc)
        if mode == "raising":
            raise RuntimeError("callback boom")

    async def record_async(exc: Exception) -> None:
        record(exc)

    callback = {"sync": record, "raising": record, "async": record_async, "none": None, "desync": record_async}[mode]
    if mode != "desync":
        fake_panel.drop()  # the panel closes the socket: the first keep-alive read sees EOF
    await p.start_keepalive(1.0, on_disconnect=callback)
    task = p._keepalive_task
    assert task is not None
    if mode == "desync":
        while b"@    1!H\r" not in fake_panel.requests:  # noqa: ASYNC110 - polls the fake's request log
            await asyncio.sleep(0.01)
        fake_panel.script("!X005", "+C")  # a reply that answers another command closes the session
        with pytest.raises(DMPInvalidResponseError):
            await p.bypass_zone(5)

    await asyncio.wait_for(asyncio.shield(task), timeout=5)
    assert not p.is_connected
    assert key not in panel_mod._ACTIVE_CONNECTIONS
    assert task.done()
    assert not task.cancelled()
    assert [type(e) for e in seen] == ([] if mode == "none" else [DMPConnectionError])
