"""Connect/disconnect/reconnect-guard tests (PYDMP-001)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import pickle
from datetime import date
from typing import TYPE_CHECKING

import pytest

from pydmp import AuthFailure, DMPTransportSync
from pydmp.exceptions import (
    DMPAuthenticationError,
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
    DMPSessionExpiredError,
    DMPTimeoutError,
)
from pydmp.model.snapshot import FirmwareLevel, PanelIdentity
from pydmp.panel import DMPPanel
from pydmp.testing import Scenario
from tests.fakes import IDENTITY_READ

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydmp.panel.core import DisconnectCallback
    from pydmp.testing import FakePanel

    from .bench import PanelTarget


async def _connect_once(
    target: PanelTarget,
    account: str,
    key: str,
    *,
    via: str = "async",
    timeout: float = 2.0,  # noqa: ASYNC109
) -> DMPError | None:
    """Connect (async ``DMPPanel`` or ``DMPTransportSync``) and disconnect; return what ``connect()`` raised."""
    if via == "sync":
        transport = DMPTransportSync(target.host, account, key, port=target.port, timeout=timeout)
        try:
            transport.connect()
            transport.disconnect()
        except DMPError as exc:
            assert not transport.is_connected
            return exc
        finally:
            transport.close()
        return None
    panel = DMPPanel(port=target.port, timeout=timeout)
    try:
        await panel.connect(target.host, account, key)
    except DMPError as exc:
        assert not panel.is_connected
        return exc
    await panel.disconnect()
    return None


@pytest.mark.parametrize(
    ("via", "script", "wrong", "expected"),
    [
        pytest.param("async", None, "", None, id="+V0", marks=pytest.mark.bench),
        pytest.param("sync", "+V1200001", "", None, id="+V1"),
        pytest.param(
            "sync",
            None,
            "key",
            AuthFailure.WRONG_KEY,
            id="-VC",
            marks=pytest.mark.bench,
        ),
        pytest.param("async", "-VA", "", AuthFailure.NOT_ALLOWED, id="-VA"),
        pytest.param("async", "-VB", "", AuthFailure.BUSY, id="-VB"),
        pytest.param(
            "async",
            None,
            "account",
            AuthFailure.ACCOUNT_MISMATCH,
            id="-VU",
            marks=pytest.mark.bench,
        ),
        pytest.param("async", "--", "", DMPConnectionError, id="--"),
        pytest.param("async", "+V", "", DMPConnectionError, id="+V"),
        pytest.param("async", "+VX", "", DMPConnectionError, id="+VX-undecodable"),
        pytest.param("async", "", "", DMPConnectionError, id="empty"),
        pytest.param("async", "hold", "", DMPTimeoutError, id="silence"),
        pytest.param(
            "implicit",
            None,
            "",
            None,
            id="implicit-login-listener",
            marks=pytest.mark.bench,
        ),
        # The identity read after login (Version "? ", Identity "?ZX1"): a refused or malformed reply fails
        # connect() with DMPConnectionError (the 1.x contract), the typed reply error as its __cause__.
        pytest.param("async", ("? ", "--"), "", (DMPConnectionError, DMPCommandRejectedError), id="identity-refused"),
        pytest.param(
            "async",
            ("?ZX1", "*ZX1000B9402C5AZ00035FE1"),
            "",
            (DMPConnectionError, DMPInvalidResponseError),
            id="identity-malformed",
        ),
    ],
)
async def test_login_outcomes(
    panel_target: PanelTarget,
    caplog: pytest.LogCaptureFixture,
    *,
    via: str,
    script: str | tuple[str, str] | None,
    wrong: str,
    expected: AuthFailure | type[DMPError] | tuple[type[DMPError], type[BaseException]] | None,
) -> None:
    # Login !V2: only +V0/+V1 log in; -VC/-VA/-VB/-VU are typed refusals; anything else is a connection
    # error. The key never reaches a message or a log line, and a failed connect() leaves nothing behind.
    # A tuple script is (request prefix, reply) instead of the !V2 reply; a tuple expectation is
    # (error type, type of its __cause__).
    fake = panel_target.fake
    if via == "implicit":
        # Framing/Session [bench] open item 1: what port 2011 answers to the first !V2 is panel
        # configuration; connect() must neither hang nor raise an untyped error.
        if fake is not None:
            pytest.skip("bench only: the reply of an implicit-login listener is unconfirmed")
        outcome = await asyncio.wait_for(
            _connect_once(panel_target, panel_target.account, panel_target.key),
            10,
        )
        logging.getLogger(__name__).warning("implicit-login listener: connect() -> %r", type(outcome).__name__)
        return
    if fake is not None and script is not None:
        fake.hold() if script == "hold" else fake.script(*(script if isinstance(script, tuple) else ("!V2", script)))
    account = str(int(panel_target.account) + 1) if wrong == "account" else panel_target.account
    key = panel_target.key[::-1] if wrong == "key" else panel_target.key
    with caplog.at_level(logging.DEBUG, logger="pydmp"):
        error = await _connect_once(
            panel_target,
            account,
            key,
            via=via,
            timeout=0.2 if script == "hold" else 2.0,
        )
    if fake is not None and isinstance(script, tuple):
        # A failed identity read logs out (!V0) before closing, like disconnect(): whether closing the socket
        # frees a logged-in session is [bench] open item 2.
        assert fake.requests[-1][6:-1] == b"!V0"
    if isinstance(expected, AuthFailure):
        assert type(error) is DMPAuthenticationError
        assert error.reason is expected
        assert error.requires_reauth is (expected is AuthFailure.WRONG_KEY)
        assert pickle.loads(pickle.dumps(error)).reason is expected  # noqa: S301 - our own object
    elif isinstance(expected, tuple):
        assert error is not None, "connect() did not raise"
        assert (type(error), type(error.__cause__)) == expected
    else:
        assert type(error) is expected if expected is not None else error is None
    for secret in {key, panel_target.key}:
        assert secret not in f"{error!s}{error!r}{caplog.text}"
    if error is not None and script != "hold":
        # The socket and the one-connection guard are released: a retry with the right key logs in.
        assert await _connect_once(panel_target, panel_target.account, panel_target.key) is None


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("firmware", "warns"),
    [
        pytest.param(213, False, id="213-verified (Sources and confidence: firmware evidence is v213)"),
        pytest.param(214, True, id="214-newer-warns-once (newest layouts, one WARNING per connection)"),
    ],
)
async def test_identity_cached_and_selects_layout(
    make_fake_panel: Callable[..., FakePanel], caplog: pytest.LogCaptureFixture, *, firmware: int, warns: bool
) -> None:
    # connect() reads Version "? " and Identity "?ZX1" once, after login; identity is then a cached read,
    # stays readable after disconnect(), is gone after a failed connect() (it may have been another panel) and
    # is read again on the next connect().
    fake = make_fake_panel(Scenario(firmware=firmware))
    panel = DMPPanel(port=fake.port, timeout=2.0)
    with pytest.raises(DMPConnectionError):
        _ = panel.identity  # never connected
    with caplog.at_level(logging.WARNING, logger="pydmp"):
        await panel.connect(fake.host, "1", "ABCD1234")
    identity = panel.identity
    assert identity == PanelIdentity(
        mac="000b9402c5a9",
        serial="00035FE1",
        model="X150",
        firmware_level=FirmwareLevel(firmware),
        build_date=date(2021, 12, 17),
    )
    assert panel.identity is identity
    assert [frame[6:-1] for frame in fake.requests] == [b"!V2ABCD1234", b"? ", b"?ZX1"]
    warnings = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warnings) == warns
    # The two levels, and the programming pages' refusal of the 6xx line (no newest-layout fallback there).
    assert all("214" in message and "213" in message and "600" in message for message in warnings)
    await panel.disconnect()
    assert panel.identity is identity
    fake.script("? ", "--")
    with pytest.raises(DMPConnectionError):
        await panel.connect(fake.host, "1", "ABCD1234")
    with pytest.raises(DMPConnectionError):
        _ = panel.identity
    fake.scenario = dataclasses.replace(fake.scenario, mac="0123456789AB")
    await panel.connect(fake.host, "1", "ABCD1234")
    try:
        assert panel.identity.mac == "0123456789ab"
    finally:
        await panel.disconnect()


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - the fake records on its own thread
            await asyncio.sleep(0)


def _delay(monkeypatch: pytest.MonkeyPatch, method: str, seconds: float) -> None:
    """Make every call of the ``Session`` coroutine ``method`` wait ``seconds`` first."""
    from pydmp.session.session import Session

    now = getattr(Session, method)

    async def late(self: Session, *args: object, **kwargs: object) -> None:
        await asyncio.sleep(seconds)
        await now(self, *args, **kwargs)

    monkeypatch.setattr(Session, method, late)


async def _start_slow_disconnect(
    p: DMPPanel, fake: FakePanel, monkeypatch: pytest.MonkeyPatch, *, step: str, lost: list[Exception]
) -> asyncio.Task[None] | None:
    """Start a disconnect that stays pending in ``step`` and return once the panel has let the session go.

    ``"logout"``: an explicit ``disconnect()`` awaits a slow ``!V0`` (its task is returned). ``"close"``: the
    keep-alive sees ``+V`` and its teardown awaits a slow socket close.
    """
    _delay(monkeypatch, step, 0.2)
    pending = None
    if step == "logout":
        pending = asyncio.create_task(p.disconnect())
    else:
        fake.script("!H", "+V")
        await p.start_keepalive(1.0, on_disconnect=lost.append)
    await _until(lambda: not p.is_connected)
    return pending


async def _cancel_logout(p: DMPPanel, fake: FakePanel, *, paced: bool) -> None:
    """Cancel a ``disconnect()`` in its logout (a sync ``close()`` bound).

    The guard is released at once, and the old socket is closed by the teardown task the cancel does not
    reach (bounded by the ``!V0`` timeout). Unpaced: ``!V0`` is sent and never answered. Paced: ``!V0`` still
    waits on the pacer (not yet sent) when the cancel lands.
    """
    old = p._session
    assert old is not None
    task = asyncio.create_task(p.disconnect())
    if paced:
        await asyncio.sleep(0.05)
    else:
        fake.script("!V0")  # no answer
        await _until(lambda: b"@    1!V0\r" in fake.requests)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (p.is_connected, b"@    1!V0\r" in fake.requests) == (False, not paced)
    await _until(lambda: not old.is_connected)


async def _restart_keepalive_during_disconnect(p: DMPPanel, fake: FakePanel, lost: list[Exception]) -> None:
    """``start_keepalive()`` again while the old keep-alive's ``!H`` is on the wire, and ``disconnect()`` meanwhile.

    The restarted keep-alive then watches the session ``disconnect()`` let go; when that session ends it neither
    notifies nor touches the panel (``lost()`` checks it still watches the panel's session).
    """
    fake.script("!H")  # recorded, never answered: the restart waits for it (up to the 0.5 s reply timeout)
    await p.start_keepalive(1.0, on_disconnect=lost.append)
    await _until(lambda: b"@    1!H\r" in fake.requests)
    restart = asyncio.create_task(p.start_keepalive(1.0, on_disconnect=lost.append))
    await asyncio.sleep(0)  # the restart now waits for the old keep-alive
    await p.disconnect()
    await restart
    watcher = p._keepalive
    await _until(lambda: watcher is None or watcher._task is None or watcher._task.done())


async def _lose_connection(
    p: DMPPanel, fake: FakePanel, path: str, lost: list[Exception], *, monkeypatch: pytest.MonkeyPatch
) -> asyncio.Task[None] | None:
    """Lose ``p``'s connection the way ``path`` names; ``lost`` collects ``on_disconnect`` calls.

    Returns the task of a disconnect still pending, if ``path`` leaves one.
    """
    if path.startswith("reconnect-during-"):
        step = path.removeprefix("reconnect-during-")
        return await _start_slow_disconnect(p, fake, monkeypatch, step=step, lost=lost)
    if path == "stale-teardown":
        # The keep-alive gives up (3 wrong replies) and its own !V0 is never answered; an external
        # disconnect() meanwhile waits for that teardown instead of returning with the old socket open.
        for _ in range(3):
            fake.script("!H", "--")
        fake.script("!V0")
        await p.start_keepalive(1.0, on_disconnect=lost.append)
        await _until(lambda: b"@    1!V0\r" in fake.requests)
        await p.disconnect()
        return None
    if path == "disconnect-during-!H":
        # disconnect() does not wait for a !H already on the wire (nor send !V0 after it): it returns at once.
        fake.script("!H")
        await p.start_keepalive(1.0, on_disconnect=lost.append)
        await _until(lambda: b"@    1!H\r" in fake.requests)
        async with asyncio.timeout(0.25):  # under the 0.5 s reply timeout
            await p.disconnect()
        assert b"@    1!V0\r" not in fake.requests
        return None
    if path.startswith("logout-"):
        await _cancel_logout(p, fake, paced=path == "logout-paced-cancelled")
        return None
    if path == "restart-keepalive-during-disconnect":
        await _restart_keepalive_during_disconnect(p, fake, lost)
        return None
    if path == "under-keepalive":
        await p.start_keepalive(1.0, on_disconnect=lost.append)
    fake.expire_session() if path == "reconnect-after-+V" else fake.drop()
    if path == "disconnect-first":
        await p.disconnect()
        other = DMPPanel(port=fake.port)
        await other.connect(fake.host, "1", "ABCD1234")  # released: another instance may connect
        await other.disconnect()
    elif path == "under-keepalive":
        await _until(lambda: not p.is_connected)  # reconnect before the old keep-alive has reacted
    else:
        with pytest.raises(DMPSessionExpiredError if path == "reconnect-after-+V" else DMPConnectionError):
            await p.sensor_reset()
    return None


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("path", "notified"),
    [
        pytest.param("disconnect-first", [], id="disconnect-first"),
        pytest.param("reconnect-direct", [], id="reconnect-direct"),
        pytest.param("reconnect-after-+V", [], id="reconnect-after-+V"),
        pytest.param("under-keepalive", [], id="under-keepalive"),
        pytest.param("stale-teardown", [DMPTimeoutError], id="stale-teardown"),
        pytest.param("disconnect-during-!H", [], id="disconnect-during-!H"),
        pytest.param("logout-cancelled", [], id="logout-cancelled"),
        pytest.param("logout-paced-cancelled", [], id="logout-paced-cancelled"),
        pytest.param("restart-keepalive-during-disconnect", [], id="restart-keepalive-during-disconnect"),
        pytest.param("reconnect-during-logout", [], id="reconnect-during-logout"),
        pytest.param("reconnect-during-close", [], id="reconnect-during-close"),
    ],
)
async def test_disconnect_releases_guard_after_socket_drop(
    fake_panel: FakePanel, monkeypatch: pytest.MonkeyPatch, path: str, notified: list[type[Exception]]
) -> None:
    # PYDMP-001: an unexpected socket drop must not permanently block reconnecting the same
    # instance: disconnect() swallows the failing !V0 send and still releases the registration,
    # and connect() directly after a drop (seen by a failing command) or the panel's +V is not
    # blocked by its own registration. A keep-alive of the lost connection never tears down, notifies
    # for, or releases the guard of the connection that replaced it. A reconnect that lands while a
    # disconnect still awaits (a slow !V0, or the keep-alive's teardown closing the socket) keeps its guard.
    import pydmp.session.transport as transport_mod

    p = DMPPanel(port=fake_panel.port, timeout=0.5)
    if path == "logout-paced-cancelled":
        monkeypatch.setattr(transport_mod, "RATE_LIMIT_SECONDS", 1.0)  # read when the session opens
    await p.connect(fake_panel.host, "1", "ABCD1234")
    monkeypatch.setattr(transport_mod, "RATE_LIMIT_SECONDS", 0)  # the reconnect is not paced
    lost: list[Exception] = []
    pending = await _lose_connection(p, fake_panel, path, lost, monkeypatch=monkeypatch)
    assert not p.is_connected

    await p.connect(fake_panel.host, "1", "ABCD1234")
    await asyncio.sleep(0.6)  # past the 0.5 s !V0 timeout: time for a stale keep-alive or teardown to act
    if pending is not None:
        await pending
    assert p.is_connected
    assert [type(error) for error in lost] == notified
    with pytest.raises(DMPConnectionError):  # the live reconnect still holds the one-connection guard
        await DMPPanel(port=fake_panel.port).connect(fake_panel.host, "1", "ABCD1234")
    await p.disconnect()
    other = DMPPanel(port=fake_panel.port)
    await other.connect(fake_panel.host, "1", "ABCD1234")
    await other.disconnect()


async def test_disconnect_while_connecting_aborts_connect(
    fake_panel: FakePanel, monkeypatch: pytest.MonkeyPatch
) -> None:
    # disconnect() while connect() is still opening the socket wins: connect() raises instead of logging in
    # on a socket nothing owns, and no reader task or login outlives it.
    opened = asyncio.Event()
    open_connection = asyncio.open_connection

    async def slow_open(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        opened.set()
        await asyncio.sleep(0.05)
        return await open_connection(host, port)

    monkeypatch.setattr("asyncio.open_connection", slow_open)
    p = DMPPanel(port=fake_panel.port, timeout=1.0)
    connecting = asyncio.create_task(p.connect(fake_panel.host, "1", "ABCD1234"))
    await opened.wait()
    await p.disconnect()
    with pytest.raises(DMPConnectionError):
        await connecting
    assert not p.is_connected
    assert [task for task in asyncio.all_tasks() if task.get_name() == "pydmp-session-reader"] == []
    assert fake_panel.requests == ()
    monkeypatch.undo()
    other = DMPPanel(port=fake_panel.port)
    await other.connect(fake_panel.host, "1", "ABCD1234")  # nothing holds the one-connection guard
    await other.disconnect()


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    "second_account",
    [
        pytest.param("1", id="same-panel"),
        pytest.param("00001", id="same-panel-padded-account"),
    ],
)
async def test_second_live_instance_same_key_rejected(fake_panel: FakePanel, second_account: str) -> None:
    # PYDMP-001: a genuinely different live panel with the same (host, port, account) is still rejected;
    # Framing/Request: "1" and "00001" are the same account on the wire.
    p1 = DMPPanel(port=fake_panel.port)
    await p1.connect(fake_panel.host, "1", "ABCD1234")
    try:
        p2 = DMPPanel(port=fake_panel.port)
        with pytest.raises(DMPConnectionError):
            await p2.connect(fake_panel.host, second_account, "ABCD1234")
        # p1 logged in and read the identity; p2 was refused before any socket opened.
        assert fake_panel.requests == (b"@    1!V2ABCD1234\r", *IDENTITY_READ)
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


async def _lose_keepalive(p: DMPPanel, fake: FakePanel, trigger: str, callback: DisconnectCallback | None) -> None:
    """Start ``p``'s keep-alive twice and make it lose the connection the way ``trigger`` names."""
    if trigger == "drop":
        fake.drop()  # the panel closes the socket: the session's reader sees EOF
    elif trigger == "wrong-replies":
        for _ in range(3):
            fake.script("!H", "--")
    await p.start_keepalive(1.0, on_disconnect=callback)
    await p.start_keepalive(1.0, on_disconnect=callback)
    if trigger == "desync":
        await _until(lambda: b"@    1!H\r" in fake.requests)
        fake.script("!X005", "+C")  # a reply that answers another command closes the session
        with pytest.raises(DMPInvalidResponseError):
            await p.bypass_zone(5)


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("mode", "trigger"),
    [
        pytest.param("sync", "drop", id="sync"),
        pytest.param("async", "drop", id="async"),
        pytest.param("none", "drop", id="none"),
        pytest.param("raising", "drop", id="raising"),
        pytest.param("async", "wrong-replies", id="wrong-replies"),
        pytest.param("async", "desync", id="desync"),
    ],
)
async def test_keepalive_failure_disconnects_and_notifies(fake_panel: FakePanel, mode: str, trigger: str) -> None:
    # A lost keep-alive (socket closed, 3 replies that are not *H, or another request closing the session
    # between keep-alives) drops the connection (is_connected False, guard released), then notifies the
    # optional callback once (sync or async; callback errors are swallowed) without waiting for a !V0 to
    # the panel it gave up on, and the loop ends. Starting it twice leaves one loop: exactly 3 !H before
    # the loss.
    p = DMPPanel(port=fake_panel.port, timeout=2.0)
    await p.connect(fake_panel.host, "1", "ABCD1234")
    seen: list[tuple[type[Exception], bool, bool]] = []
    notified = asyncio.Event()

    def record(exc: Exception) -> None:
        seen.append((type(exc), p.is_connected, b"@    1!V0\r" in fake_panel.requests))
        notified.set()
        if mode == "raising":
            raise RuntimeError("callback boom")

    async def record_async(exc: Exception) -> None:
        record(exc)

    callback = {"sync": record, "raising": record, "async": record_async, "none": None}[mode]
    await _lose_keepalive(p, fake_panel, trigger, callback)
    if callback is None:
        while p.is_connected:  # noqa: ASYNC110 - no callback to wait on
            await asyncio.sleep(0.01)
    else:
        await asyncio.wait_for(notified.wait(), timeout=5)
    await asyncio.sleep(0.05)
    assert not p.is_connected
    expected = DMPTimeoutError if trigger == "wrong-replies" else DMPConnectionError
    assert seen == ([] if callback is None else [(expected, False, False)])
    if trigger == "wrong-replies":
        assert sum(frame == b"@    1!H\r" for frame in fake_panel.requests) == 3
    second = DMPPanel(port=fake_panel.port)
    await second.connect(fake_panel.host, "1", "ABCD1234")  # the one-connection guard was released
    await second.disconnect()
