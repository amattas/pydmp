"""Connect/disconnect/reconnect-guard tests (PYDMP-001)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import (
    DMPAuthenticationError,
    DMPConnectionError,
    DMPInvalidParameterError,
)
from pydmp.panel import DMPPanel
from pydmp.transport_sync import DMPTransportSync
from tests.fakes import install_fake_transport

if TYPE_CHECKING:
    from pydmp.testing import FakePanel


class _FakeTransport:
    """Minimal stand-in for DMPTransport used by connect()."""

    auth_response = b""
    send_error: Exception | None = None

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.port = port
        self._up = True

    @property
    def is_connected(self) -> bool:
        return self._up

    async def connect(self) -> None:
        self._up = True

    async def send_and_receive(self, data: bytes) -> bytes:
        del data
        error = type(self).send_error
        if error is not None:
            raise error
        return type(self).auth_response

    async def disconnect(self) -> None:
        self._up = False


class _FakeProtocol:
    def __init__(self, account: str, remote_key: str) -> None:
        self.account_number = account.rjust(5)
        self.remote_key = remote_key


def _install(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_transport(monkeypatch, _FakeTransport, _FakeProtocol)


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("path", ["disconnect-first", "reconnect-direct"])
async def test_disconnect_releases_guard_after_socket_drop(fake_panel: FakePanel, path: str) -> None:
    # PYDMP-001: an unexpected socket drop must not permanently block reconnecting the same
    # instance: disconnect() swallows the failing !V0 send and still releases the registration,
    # and connect() directly after a drop (seen by a failing command) is not blocked by its own
    # registration.
    import pydmp.panel as panel_mod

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


@pytest.mark.parametrize(
    ("response", "rejected"),
    [
        (b"", False),
        (b"@    1+V2KEY\r", False),
        (b"@    1-V2KEY\r", True),
        (b"@    1+!V0\r@    1-V2KEY\r", True),
    ],
)
async def test_connect_auth_rejection(monkeypatch: pytest.MonkeyPatch, response: bytes, rejected: bool) -> None:
    # A '-V2' NAK means the panel rejected the remote key: connect() raises
    # DMPAuthenticationError (a DMPConnectionError), tears down the transport,
    # and leaves no registration behind so a retry can reconnect.
    import pydmp.panel as panel_mod

    _install(monkeypatch)
    monkeypatch.setattr(_FakeTransport, "auth_response", response)
    p = DMPPanel()
    key = ("1.2.3.4", p.port, "00001")

    if not rejected:
        await p.connect("1.2.3.4", "00001", "KEY")
        assert p.is_connected
        await p.disconnect()
        return

    with pytest.raises(DMPAuthenticationError) as exc_info:
        await p.connect("1.2.3.4", "00001", "KEY")
    assert "KEY" not in str(exc_info.value)
    assert isinstance(exc_info.value, DMPConnectionError)
    assert not p.is_connected
    assert p._connection is None
    assert key not in panel_mod._ACTIVE_CONNECTIONS

    monkeypatch.setattr(_FakeTransport, "auth_response", b"@    1+V2KEY\r")
    await p.connect("1.2.3.4", "00001", "KEY")
    assert p.is_connected
    await p.disconnect()


@pytest.mark.parametrize("mode", ["sync", "async", "none", "raising"])
async def test_keepalive_failure_disconnects_and_notifies(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    # A failed keep-alive send must drop the connection (is_connected False,
    # guard released), notify the optional callback (sync or async; callback
    # errors are swallowed) and end the loop.
    import pydmp.panel as panel_mod

    _install(monkeypatch)
    p = DMPPanel()
    await p.connect("1.2.3.4", "00001", "KEY")
    key = ("1.2.3.4", p.port, "00001")

    seen: list[Exception] = []
    done = asyncio.Event()

    def record(exc: Exception) -> None:
        seen.append(exc)
        done.set()
        if mode == "raising":
            raise RuntimeError("callback boom")

    async def record_async(exc: Exception) -> None:
        record(exc)

    callback = {"sync": record, "raising": record, "async": record_async, "none": None}[mode]
    boom = DMPConnectionError("link down")
    await p.start_keepalive(1.0, on_disconnect=callback)
    task = p._keepalive_task
    assert task is not None
    monkeypatch.setattr(_FakeTransport, "send_error", boom)

    await asyncio.wait_for(asyncio.shield(task), timeout=5)
    assert not p.is_connected
    assert key not in panel_mod._ACTIVE_CONNECTIONS
    assert task.done() and not task.cancelled()
    assert seen == ([] if mode == "none" else [boom])
