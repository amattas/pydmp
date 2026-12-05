"""Connect/disconnect/reconnect-guard tests (PYDMP-001)."""

from __future__ import annotations

import asyncio
import logging
import pickle
from typing import TYPE_CHECKING

import pytest

from pydmp import AuthFailure, DMPTransportSync
from pydmp.exceptions import (
    DMPAuthenticationError,
    DMPConnectionError,
    DMPError,
    DMPInvalidParameterError,
    DMPTimeoutError,
)
from pydmp.panel import DMPPanel

if TYPE_CHECKING:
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
        pytest.param("sync", None, "key", AuthFailure.WRONG_KEY, id="-VC", marks=pytest.mark.bench),
        pytest.param("async", "-VA", "", AuthFailure.NOT_ALLOWED, id="-VA"),
        pytest.param("async", "-VB", "", AuthFailure.BUSY, id="-VB"),
        pytest.param("async", None, "account", AuthFailure.ACCOUNT_MISMATCH, id="-VU", marks=pytest.mark.bench),
        pytest.param("async", "--", "", DMPConnectionError, id="--"),
        pytest.param("async", "", "", DMPConnectionError, id="empty"),
        pytest.param("async", "hold", "", DMPTimeoutError, id="silence"),
        pytest.param("implicit", None, "", None, id="implicit-login-listener", marks=pytest.mark.bench),
    ],
)
async def test_login_outcomes(
    panel_target: PanelTarget,
    caplog: pytest.LogCaptureFixture,
    *,
    via: str,
    script: str | None,
    wrong: str,
    expected: AuthFailure | type[DMPError] | None,
) -> None:
    # Login !V2: only +V0/+V1 log in; -VC/-VA/-VB/-VU are typed refusals; anything else is a connection
    # error. The key never reaches a message or a log line, and a failed connect() leaves nothing behind.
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
        fake.hold() if script == "hold" else fake.script("!V2", script)
    account = str(int(panel_target.account) + 1) if wrong == "account" else panel_target.account
    key = panel_target.key[::-1] if wrong == "key" else panel_target.key
    with caplog.at_level(logging.DEBUG, logger="pydmp"):
        error = await _connect_once(panel_target, account, key, via=via, timeout=0.2 if script == "hold" else 2.0)
    if isinstance(expected, AuthFailure):
        assert type(error) is DMPAuthenticationError
        assert error.reason is expected
        assert error.requires_reauth is (expected is AuthFailure.WRONG_KEY)
        assert pickle.loads(pickle.dumps(error)).reason is expected  # noqa: S301 - our own object
    else:
        assert type(error) is expected if expected is not None else error is None
    for secret in {key, panel_target.key}:
        assert secret not in f"{error!s}{error!r}{caplog.text}"
    if error is not None and script != "hold":
        # The socket and the one-connection guard are released: a retry with the right key logs in.
        assert await _connect_once(panel_target, panel_target.account, panel_target.key) is None


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("path", ["disconnect-first", "reconnect-direct"])
async def test_disconnect_releases_guard_after_socket_drop(fake_panel: FakePanel, path: str) -> None:
    # PYDMP-001: an unexpected socket drop must not permanently block reconnecting the same
    # instance: disconnect() swallows the failing !V0 send and still releases the registration,
    # and connect() directly after a drop (seen by a failing command) is not blocked by its own
    # registration.
    import pydmp.panel.core as panel_mod

    p = DMPPanel(port=fake_panel.port)
    await p.connect(fake_panel.host, "1", "ABCD1234")
    key = (fake_panel.host, fake_panel.port, "1")
    assert key in panel_mod._ACTIVE_CONNECTIONS

    fake_panel.drop()
    if path == "disconnect-first":
        await p.disconnect()
        assert key not in panel_mod._ACTIVE_CONNECTIONS
    else:
        with pytest.raises(DMPConnectionError):
            await p.sensor_reset()
    assert not p.is_connected

    await p.connect(fake_panel.host, "1", "ABCD1234")
    assert p.is_connected
    await p.disconnect()
    assert key not in panel_mod._ACTIVE_CONNECTIONS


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
    ("sync", "remote_key"),
    [
        pytest.param(False, "ABCD1234\n", id="async: trailing LF"),
        pytest.param(True, "ABCDÄ234", id="sync: non-ASCII"),
    ],
)
async def test_connect_rejects_unframeable_key_before_opening_socket(
    fake_panel: FakePanel, *, sync: bool, remote_key: str
) -> None:
    # Framing/Request: a key that cannot form a printable-ASCII !V2 body fails before any socket opens.
    panel = DMPPanel(port=fake_panel.port)
    if sync:
        with pytest.raises(DMPInvalidParameterError):
            DMPTransportSync(fake_panel.host, "1", remote_key, port=fake_panel.port)
    else:
        with pytest.raises(DMPInvalidParameterError):
            await panel.connect(fake_panel.host, "1", remote_key)
    assert not panel.is_connected
    await asyncio.sleep(0.05)
    assert fake_panel.requests == ()


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("mode", ["sync", "async", "none", "raising"])
async def test_keepalive_failure_disconnects_and_notifies(fake_panel: FakePanel, mode: str) -> None:
    # A failed keep-alive send must drop the connection (is_connected False,
    # guard released), notify the optional callback (sync or async; callback
    # errors are swallowed) and end the loop.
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

    callback = {"sync": record, "raising": record, "async": record_async, "none": None}[mode]
    fake_panel.drop()  # the panel closes the socket: the first keep-alive read sees EOF
    await p.start_keepalive(1.0, on_disconnect=callback)
    task = p._keepalive_task
    assert task is not None

    await asyncio.wait_for(asyncio.shield(task), timeout=5)
    assert not p.is_connected
    assert key not in panel_mod._ACTIVE_CONNECTIONS
    assert task.done()
    assert not task.cancelled()
    assert [type(e) for e in seen] == ([] if mode == "none" else [DMPConnectionError])
