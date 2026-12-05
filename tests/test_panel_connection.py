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
    DMPTimeoutError,
)
from pydmp.model.snapshot import FirmwareLevel, PanelIdentity
from pydmp.panel import DMPPanel
from pydmp.testing import Scenario
from tests.fakes import IDENTITY_READ

if TYPE_CHECKING:
    from collections.abc import Callable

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
        transport = DMPTransportSync(
            target.host, account, key, port=target.port, timeout=timeout
        )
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
        pytest.param(
            "async",
            ("? ", "--"),
            "",
            (DMPConnectionError, DMPCommandRejectedError),
            id="identity-refused",
        ),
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
    expected: (
        AuthFailure | type[DMPError] | tuple[type[DMPError], type[BaseException]] | None
    ),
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
            pytest.skip(
                "bench only: the reply of an implicit-login listener is unconfirmed"
            )
        outcome = await asyncio.wait_for(
            _connect_once(panel_target, panel_target.account, panel_target.key),
            10,
        )
        logging.getLogger(__name__).warning(
            "implicit-login listener: connect() -> %r", type(outcome).__name__
        )
        return
    if fake is not None and script is not None:
        (
            fake.hold()
            if script == "hold"
            else fake.script(
                *(script if isinstance(script, tuple) else ("!V2", script))
            )
        )
    account = (
        str(int(panel_target.account) + 1)
        if wrong == "account"
        else panel_target.account
    )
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
        assert pickle.loads(pickle.dumps(error)).reason is expected
    elif isinstance(expected, tuple):
        assert error is not None, "connect() did not raise"
        assert (type(error), type(error.__cause__)) == expected
    else:
        assert type(error) is expected if expected is not None else error is None
    for secret in {key, panel_target.key}:
        assert secret not in f"{error!s}{error!r}{caplog.text}"
    if error is not None and script != "hold":
        # The socket and the one-connection guard are released: a retry with the right key logs in.
        assert (
            await _connect_once(panel_target, panel_target.account, panel_target.key)
            is None
        )


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("firmware", "warns"),
    [
        pytest.param(
            213,
            False,
            id="213-verified (Sources and confidence: firmware evidence is v213)",
        ),
        pytest.param(
            214,
            True,
            id="214-newer-warns-once (newest layouts, one WARNING per connection)",
        ),
    ],
)
async def test_identity_cached_and_selects_layout(
    make_fake_panel: Callable[..., FakePanel],
    caplog: pytest.LogCaptureFixture,
    *,
    firmware: int,
    warns: bool,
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
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
    ]
    assert len(warnings) == warns
    assert all(
        "214" in message and "213" in message for message in warnings
    )  # the two levels only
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


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("path", ["disconnect-first", "reconnect-direct"])
async def test_disconnect_releases_guard_after_socket_drop(
    fake_panel: FakePanel, path: str
) -> None:
    # PYDMP-001: an unexpected socket drop must not permanently block reconnecting the same
    # instance: disconnect() swallows the failing !V0 send and still releases the registration,
    # and connect() directly after a drop (seen by a failing command) is not blocked by its own
    # registration.
    p = DMPPanel(port=fake_panel.port)
    await p.connect(fake_panel.host, "1", "ABCD1234")

    fake_panel.drop()
    if path == "disconnect-first":
        await p.disconnect()
        other = DMPPanel(port=fake_panel.port)
        await other.connect(
            fake_panel.host, "1", "ABCD1234"
        )  # released: another instance may connect
        await other.disconnect()
    else:
        with pytest.raises(DMPConnectionError):
            await p.sensor_reset()
    assert not p.is_connected

    await p.connect(fake_panel.host, "1", "ABCD1234")
    assert p.is_connected
    await p.disconnect()
    other = DMPPanel(port=fake_panel.port)
    await other.connect(fake_panel.host, "1", "ABCD1234")
    await other.disconnect()


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    "second_account",
    [
        pytest.param("1", id="same-panel"),
        pytest.param("00001", id="same-panel-padded-account"),
    ],
)
async def test_second_live_instance_same_key_rejected(
    fake_panel: FakePanel, second_account: str
) -> None:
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
@pytest.mark.parametrize(
    ("mode", "trigger"),
    [
        pytest.param("sync", "drop", id="sync"),
        pytest.param("async", "drop", id="async"),
        pytest.param("none", "drop", id="none"),
        pytest.param("raising", "drop", id="raising"),
        pytest.param("async", "wrong-replies", id="wrong-replies"),
    ],
)
async def test_keepalive_failure_disconnects_and_notifies(
    fake_panel: FakePanel, mode: str, trigger: str
) -> None:
    # A lost keep-alive (socket closed, or 3 replies that are not *H) drops the connection (is_connected
    # False, guard released), then notifies the optional callback once (sync or async; callback errors
    # are swallowed), and the loop ends.
    p = DMPPanel(port=fake_panel.port, timeout=2.0)
    await p.connect(fake_panel.host, "1", "ABCD1234")
    seen: list[tuple[type[Exception], bool]] = []
    notified = asyncio.Event()

    def record(exc: Exception) -> None:
        seen.append((type(exc), p.is_connected))
        notified.set()
        if mode == "raising":
            raise RuntimeError("callback boom")

    async def record_async(exc: Exception) -> None:
        record(exc)

    callback = {"sync": record, "raising": record, "async": record_async, "none": None}[
        mode
    ]
    if trigger == "drop":
        fake_panel.drop()  # the panel closes the socket: the session's reader sees EOF
    else:
        for _ in range(3):
            fake_panel.script("!H", "--")
    await p.start_keepalive(1.0, on_disconnect=callback)

    if callback is None:
        while p.is_connected:  # noqa: ASYNC110 - no callback to wait on
            await asyncio.sleep(0.01)
    else:
        await asyncio.wait_for(notified.wait(), timeout=5)
    await asyncio.sleep(0.05)
    assert not p.is_connected
    expected = DMPTimeoutError if trigger == "wrong-replies" else DMPConnectionError
    assert seen == ([] if callback is None else [(expected, False)])
    second = DMPPanel(port=fake_panel.port)
    await second.connect(
        fake_panel.host, "1", "ABCD1234"
    )  # the one-connection guard was released
    await second.disconnect()
