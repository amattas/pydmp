"""Connect/disconnect/reconnect-guard tests (PYDMP-001)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pydmp import DMPTransportSync
from pydmp.exceptions import DMPConnectionError, DMPInvalidParameterError
from pydmp.panel import DMPPanel
from tests.fakes import wait_until

if TYPE_CHECKING:
    from pydmp.testing import FakePanel


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("path", ["disconnect-first", "reconnect-direct", "logout-cancelled"])
async def test_disconnect_releases_guard_after_socket_drop(fake_panel: FakePanel, path: str) -> None:
    # PYDMP-001: an unexpected socket drop must not permanently block reconnecting the same
    # instance: disconnect() swallows the failing !V0 send and still releases the registration,
    # and connect() directly after a drop (seen by a failing command) is not blocked by its own
    # registration. A disconnect cancelled while !V0 waits for its reply (a sync close() bound)
    # still releases the registration and closes the socket.
    import pydmp.panel.core as panel_mod

    p = DMPPanel(port=fake_panel.port)
    await p.connect(fake_panel.host, "1", "ABCD1234")
    key = (fake_panel.host, fake_panel.port, "1")
    assert key in panel_mod._ACTIVE_CONNECTIONS

    if path == "logout-cancelled":
        fake_panel.script("!V0")  # no answer
        task = asyncio.create_task(p.disconnect())
        await asyncio.to_thread(wait_until, lambda: b"@    1!V0\r" in fake_panel.requests)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert key not in panel_mod._ACTIVE_CONNECTIONS
    elif path == "disconnect-first":
        fake_panel.drop()
        await p.disconnect()
        assert key not in panel_mod._ACTIVE_CONNECTIONS
    else:
        fake_panel.drop()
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
