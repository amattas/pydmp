"""``DMPTransportSync``: a synchronous session over the fake panel."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPCommandRejectedError, DMPConnectionError, DMPSessionExpiredError
from pydmp.testing import Scenario
from pydmp.transport_sync import DMPTransportSync
from pydmp.wire import registry
from pydmp.wire.replies import Data, KeepAlive

if TYPE_CHECKING:
    from pydmp.testing import FakePanel


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("fake_panel", [Scenario(key="TESTKEY ")], indirect=True)
def test_transport_sync_connect_disconnect(fake_panel: FakePanel) -> None:
    t = DMPTransportSync(fake_panel.host, "1", "TESTKEY", port=fake_panel.port, timeout=1.0)
    t.connect()
    assert t.is_connected
    # Login !V2: the key goes out as exactly 8 bytes, right-padded with spaces.
    assert list(fake_panel.requests) == [b"@    1!V2TESTKEY \r"]

    # A command goes out framed for the account; its reply comes back typed.
    assert t.send_command(registry.KEEP_ALIVE.build()) == KeepAlive()
    assert fake_panel.requests[-1] == b"@    1!H\r"
    # Zones ?WB: a cursor-group request takes its group for that one request.
    reply = t.send_command(registry.ZONE_SCAN_START.build(start=1))
    assert isinstance(reply, Data)
    assert reply.root == "WB"
    assert fake_panel.requests[-1] == b"@    1?WB**Y001\r"

    t.disconnect()
    # DISCONNECT should be sent
    assert fake_panel.requests[-1] == b"@    1!V0\r"
    assert not t.is_connected


@pytest.mark.usefixtures("rate_limit_off")
def test_sync_disconnect_exception_path_and_context_manager(fake_panel: FakePanel) -> None:
    t = DMPTransportSync(fake_panel.host, "1", "ABCD1234", port=fake_panel.port)

    # The logout of a never-connected session fails; disconnect swallows it.
    t.disconnect()
    assert not t.is_connected

    # Context manager calls connect/disconnect without raising
    with DMPTransportSync(fake_panel.host, "1", "ABCD1234", port=fake_panel.port) as live:
        assert live.is_connected
    assert not live.is_connected
    # connect() is idempotent: a second call keeps the open, logged-in session (no second socket or login).
    t.connect()
    t.connect()
    t.disconnect()
    assert fake_panel.requests == (b"@    1!V2ABCD1234\r", b"@    1!V0\r") * 2


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("reply", "cause"),
    [
        pytest.param("--", DMPCommandRejectedError, id="-- (generic reject)"),
        pytest.param("+V", DMPSessionExpiredError, id="+V (session reset)"),
    ],
)
def test_sync_connect_closes_on_unexpected_login_reply(
    fake_panel: FakePanel, reply: str, cause: type[Exception]
) -> None:
    # Login !V2: as DMPPanel.connect, a reply that is not a login reply fails the connect and closes it.
    fake_panel.script("!V2ABCD1234", reply)
    t = DMPTransportSync(fake_panel.host, "1", "ABCD1234", port=fake_panel.port)
    with pytest.raises(DMPConnectionError) as caught:
        t.connect()
    assert type(caught.value.__cause__ or caught.value) is cause
    assert not t.is_connected
