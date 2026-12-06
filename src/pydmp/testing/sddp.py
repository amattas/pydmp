"""``FakeSddpPanel``: a DMP panel's SDDP side on a loopback UDP socket (docs/protocol.md "Discovery (SDDP)").

An independent oracle: it imports nothing from pydmp and builds and parses its own datagrams, so a parser bug
and a fake bug cannot cancel out. It answers ``SEARCH`` with ``SDDP/1.0 200 OK`` (``Tran`` echoed after
``Host``) and sends ``NOTIFY ALIVE`` on request.

Interpretation: the reply comes from a fresh ephemeral port, not from the requester's port number as the
reference says (two loopback sockets cannot share one address and port for unicast delivery); it is never
the port the ``SEARCH`` was sent to, which is what a client must not filter on.
"""

import socket
import threading
from types import TracebackType
from typing import Final, Self, final

_POLL: Final = 0.05


@final
class FakeSddpPanel:
    """One panel's SDDP endpoint, served from its own thread until :meth:`close`.

    Attributes:
        mac: The MAC in ``Host``, as given (any case).
    """

    def __init__(
        self,
        *,
        mac: str,
        model: str = "XR150",
        ip: str = "127.0.0.1",
        max_age: int = 90,
    ) -> None:
        """Bind ``(ip, 0)`` and start answering.

        Args:
            mac: The MAC advertised in ``Host``.
            model: The model; ``Host`` prefix lower-cased, ``Type`` suffix as given.
            ip: The address to bind; ``From`` always carries it.
            max_age: The ``Max-Age`` advertised.
        """
        self.mac = mac
        self._model, self._ip, self._max_age = model, ip, max_age
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind((ip, 0))
        self._sock.settimeout(_POLL)
        self._lock = threading.Lock()
        self._requests: list[bytes] = []
        self._reply_ports: list[int] = []
        self._extra: list[bytes | None] = []
        self._held = False
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="fake-sddp", daemon=True)
        self._thread.start()

    @property
    def address(self) -> tuple[str, int]:
        """The bound address (where a ``SEARCH`` goes)."""
        host, port = self._sock.getsockname()
        return str(host), int(port)

    @property
    def requests(self) -> tuple[bytes, ...]:
        """Every datagram received, in order."""
        with self._lock:
            return tuple(self._requests)

    @property
    def reply_ports(self) -> tuple[int, ...]:
        """The source port of every datagram sent (replies and notifies)."""
        with self._lock:
            return tuple(self._reply_ports)

    def script_reply(self, datagram: bytes | None = None) -> None:
        """Send one more datagram after the next ``200 OK``: ``datagram``, or a duplicate of that reply."""
        with self._lock:
            self._extra.append(datagram)

    def hold(self) -> None:
        """Stop answering ``SEARCH`` (requests are still recorded)."""
        with self._lock:
            self._held = True

    def notify(self, to: tuple[str, int], *, model: str | None = None) -> None:
        """Send one ``NOTIFY ALIVE`` to ``to``, from ``ip`` (``model`` overrides the model for this one)."""
        self._send([self._datagram("NOTIFY ALIVE SDDP/1.0", None, model or self._model)], to)

    def close(self) -> None:
        """Stop the thread and close the socket (idempotent)."""
        self._closed.set()
        self._thread.join()
        self._sock.close()

    def __enter__(self) -> Self:
        """Return this fake."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the fake."""
        self.close()

    def _serve(self) -> None:
        while not self._closed.is_set():
            try:
                data, peer = self._sock.recvfrom(2048)
            except TimeoutError:
                continue
            self._answer(data, peer)

    def _answer(self, data: bytes, peer: tuple[str, int]) -> None:
        answered, tran = _search(data, f"dmp:security:{self._model}")
        with self._lock:
            self._requests.append(data)
            if not answered or self._held:
                return
            extra, self._extra = self._extra, []
        reply = self._datagram("SDDP/1.0 200 OK", tran, self._model)
        self._send([reply, *(reply if item is None else item for item in extra)], peer)

    def _send(self, datagrams: list[bytes], to: tuple[str, int]) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
            out.bind((self._ip, 0))
            for datagram in datagrams:
                out.sendto(datagram, to)
            with self._lock:
                self._reply_ports.extend(out.getsockname()[1] for _ in datagrams)

    def _datagram(self, start: str, tran: str | None, model: str) -> bytes:
        lines = [
            start,
            f'From: "{self._ip}:1902"',
            f'Host: "{model.lower()}-{self.mac}"',
        ]
        if tran is not None:
            lines.append(f"Tran: {tran}")
        lines += [
            f"Max-Age: {self._max_age}",
            f'Type: "dmp:security:{model}"',
            'Primary-Proxy: "security"',
            'Proxies: "security"',
            'Manufacturer: "DMP"',
            f'Model: "{model}"',
            'Driver: "dmp_security_panel.c4z"',
        ]
        return "".join(line + "\r\n" for line in lines).encode("ascii")


def _search(data: bytes, sddp_type: str) -> tuple[bool, str | None]:
    """Whether ``data`` is a ``SEARCH`` this panel answers, and its ``Tran`` (``None`` without one)."""
    start, *lines = data.decode("ascii", "replace").split("\r\n")
    verb, _, rest = start.partition(" ")
    target, _, version = rest.partition(" ")
    matches = target in {"*", sddp_type} or sddp_type.startswith(target + ":")
    trans = [value.strip() for name, _, value in (line.partition(":") for line in lines) if name.lower() == "tran"]
    return verb == "SEARCH" and version == "SDDP/1.0" and matches, (trans[0] if trans else None)
