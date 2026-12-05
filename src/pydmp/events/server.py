"""Temporary: the 1.x listener plus ``subscribe``/``port``, so the red rows exercise today's behaviour."""

from ..status_server import DMPStatusServer as _Legacy
from .parser import parse_s3_message


class DMPStatusServer(_Legacy):  # noqa: D101
    def __init__(self, host: str = "127.0.0.1", port: int = 5001, **_: float) -> None:  # noqa: D107 - 2.0 options ignored
        super().__init__(host, port)

    def subscribe(self, cb):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN201, D102
        def adapter(msg):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN202
            return cb(parse_s3_message(msg))

        self.register_callback(adapter)
        return lambda: self.remove_callback(adapter)

    port = property(lambda self: self._server.sockets[0].getsockname()[1])
