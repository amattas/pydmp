from __future__ import annotations

import pytest

from pydmp.transport_sync import DMPTransportSync
from pydmp.wire import registry


class _FakeTransport:
    def __init__(self, host: str, port: int, timeout: float, fail_send: bool = False) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.connected = False
        self.sent: list[bytes] = []
        self.calls: list[bytes] = []
        self._fail_send = fail_send

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def send_and_receive(self, data: bytes) -> bytes:
        self.sent.append(bytes(data))
        self.calls.append(bytes(data))
        if self._fail_send:
            raise RuntimeError("fail")
        return b""

    @property
    def is_connected(self) -> bool:
        return self.connected


def test_transport_sync_connect_disconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    # patch the class used internally
    import pydmp.transport_sync as ts

    monkeypatch.setattr(ts, "DMPTransport", _FakeTransport)

    t = DMPTransportSync("h", "1", "TESTKEY", port=2011, timeout=1.0)
    t.connect()
    assert t.is_connected
    # Login !V2: the key goes out as exactly 8 bytes, right-padded with spaces.
    assert isinstance(t._transport, _FakeTransport)
    assert t._transport.sent == [b"@    1!V2TESTKEY \r"]

    # A command goes out framed for the account; an empty reply decodes to None.
    assert t.send_command(registry.KEEP_ALIVE.build()) is None
    assert t._transport.sent[-1] == b"@    1!H\r"

    t.disconnect()
    # DISCONNECT should be sent
    assert any(b"!V0" in s for s in t._transport.sent)


def test_sync_disconnect_exception_path_and_context_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    import pydmp.transport_sync as ts

    def _make_failing(host: str, port: int, timeout: float) -> _FakeTransport:
        return _FakeTransport(host, port, timeout, fail_send=True)

    monkeypatch.setattr(ts, "DMPTransport", _make_failing)
    t = DMPTransportSync("h", "1", "KEY")

    # Force exception in send_and_receive during disconnect; should be swallowed
    t.disconnect()
    assert not t.is_connected

    # Context manager calls connect/disconnect without raising (use OK transport)
    class _OkTransport:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            del host, port, timeout
            self.connected = False

        async def connect(self) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def send_and_receive(self, data: bytes) -> bytes:
            del data
            return b""

        @property
        def is_connected(self) -> bool:
            return self.connected

    created: list[_OkTransport] = []
    original_init = _OkTransport.__init__

    def tracking_init(self: _OkTransport, host: str, port: int, timeout: float) -> None:
        original_init(self, host, port, timeout)
        created.append(self)

    monkeypatch.setattr(_OkTransport, "__init__", tracking_init)
    monkeypatch.setattr(ts, "DMPTransport", _OkTransport)
    with DMPTransportSync("h", "1", "KEY"):
        assert created and created[0].connected
    assert not created[0].connected
