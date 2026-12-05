"""``FakePanel``: a protocol-accurate DMP panel on a loopback socket, hosted on its own thread.

One instance serves async tests, synchronous code and subprocess-free CLI runs alike. Every rule it
applies is from docs/protocol.md; the module docstrings of :mod:`pydmp.testing` list the interpretations
the reference leaves open. The fake never logs.
"""

import asyncio
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Self, final

from .frames import reply, split_requests
from .pages import EMPTY_WB, wa_page, wb_pages, wq_page
from .scenario import Scenario

_HOST: Final = "127.0.0.1"
_CONTROL_TIMEOUT: Final = 5.0
_READ_SIZE: Final = 4096


@dataclass(eq=False)
class _Session:
    """Per-connection session state."""

    writer: asyncio.StreamWriter
    logged_in: bool = False
    wb_pages: deque[str] | None = None
    """Pages left in the current ``?WB`` scan; ``None`` once ``*WB-`` was sent."""


_Bodies = list[str] | None
_Handler = Callable[["FakePanel", _Session, str], _Bodies]


@final
class FakePanel:
    """A DMP panel that speaks the integrator protocol on ``127.0.0.1``.

    Controls (``script``, ``drop``, ``hold``, ``expire_session``) may be called from any thread and
    take effect before they return. ``requests`` and ``violations`` are thread-safe snapshots.

    Attributes:
        scenario: The panel state served.
        host: Loopback address the server listens on.
        port: Listening port, set by :meth:`start` (``0`` before).
    """

    def __init__(self, scenario: Scenario | None = None, *, nul: bool = True) -> None:
        """Create a stopped fake.

        Args:
            scenario: Panel state; :class:`Scenario` defaults when omitted.
            nul: Append the optional NUL after each reply's CR (docs/protocol.md "Reply" **[bench]**).
        """
        self.scenario = scenario or Scenario()
        self.host = _HOST
        self.port = 0
        self._nul = nul
        self._lock = threading.Lock()
        self._requests: list[bytes] = []
        self._violations: list[str] = []
        self._scripts: dict[str, deque[tuple[str, ...]]] = {}
        self._held = False
        self._sessions: set[_Session] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._server: asyncio.Server | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start serving on a free loopback port; a no-op when already started.

        Raises:
            RuntimeError: If the server thread does not come up within 5 s.
            OSError: If the socket cannot be bound.
        """
        if self._thread is not None:
            return
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        errors: list[BaseException] = []

        def run() -> None:
            try:
                self._server = loop.run_until_complete(asyncio.start_server(self._serve, _HOST, 0))
                self.port = self._server.sockets[0].getsockname()[1]
            except BaseException as exc:  # noqa: BLE001 - re-raised by start() in the caller's thread
                errors.append(exc)
                return
            finally:
                ready.set()
            loop.run_forever()
            loop.close()

        self._thread = threading.Thread(target=run, name="pydmp-fake-panel", daemon=True)
        self._thread.start()
        if not ready.wait(_CONTROL_TIMEOUT) or errors:
            self._thread = None
            loop.close()
            raise errors[0] if errors else RuntimeError("fake panel did not start")
        self._loop = loop

    def stop(self) -> None:
        """Close every connection and the server, stop the loop and join the thread (idempotent)."""
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return
        asyncio.run_coroutine_threadsafe(self._shutdown(), loop).result(_CONTROL_TIMEOUT)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(_CONTROL_TIMEOUT)
        self._loop = self._thread = None

    def __enter__(self) -> Self:
        """Start the fake.

        Returns:
            The started fake.
        """
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop the fake."""
        self.stop()

    def script(self, prefix: str, *replies: str) -> None:
        """Answer the next request whose body starts with ``prefix`` with ``replies``, once.

        Scripts are FIFO per prefix across calls and take precedence over every session rule except
        the account check. All ``replies`` answer one request, in order (e.g.
        ``script("!X001", "*H", "+X001")``); no replies means that request gets no answer.

        Args:
            prefix: Start of the request body after ``@AAAAA``, e.g. ``"!X001"``.
            *replies: Reply bodies, e.g. ``"+X"``.
        """
        self._control(lambda: self._scripts.setdefault(prefix, deque()).append(replies))

    def drop(self) -> None:
        """Close every client connection now; new connections are still accepted."""
        self._control(self._close_sessions)

    def hold(self) -> None:
        """From now on read and record requests but answer none (until :meth:`stop`)."""

        def held() -> None:
            self._held = True

        self._control(held)

    def expire_session(self) -> None:
        """Expire every logged-in session now: send the unsolicited ``+V`` and log it out."""

        def expire() -> None:
            for session in self._sessions:
                if session.logged_in:
                    session.logged_in = False
                    session.writer.write(reply(self.scenario.account, "+V", nul=self._nul))

        self._control(expire)

    @property
    def requests(self) -> tuple[bytes, ...]:
        """Every request frame received, exactly as sent (STX and LF removed), CR included."""
        with self._lock:
            return tuple(self._requests)

    @property
    def violations(self) -> tuple[str, ...]:
        """Protocol misuse seen so far: pipelined requests, ``?WA``/``?WX`` inside a ``?WB`` scan."""
        with self._lock:
            return tuple(self._violations)

    def take_violations(self) -> tuple[str, ...]:
        """Return the violations seen so far and clear them (for tests that provoke one).

        Returns:
            The violations, oldest first.
        """
        with self._lock:
            taken, self._violations = tuple(self._violations), []
        return taken

    def _control(self, action: Callable[[], None]) -> None:
        loop = self._loop
        if loop is None:
            action()
            return

        async def run() -> None:
            action()

        asyncio.run_coroutine_threadsafe(run(), loop).result(_CONTROL_TIMEOUT)

    def _violate(self, what: str) -> None:
        with self._lock:
            self._violations.append(what)

    def _close_sessions(self) -> None:
        for session in self._sessions:
            session.writer.close()

    async def _shutdown(self) -> None:
        if self._server is not None:
            self._server.close()
        self._close_sessions()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        session = _Session(writer)
        self._sessions.add(session)
        try:
            await self._read_loop(reader, session)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self._sessions.discard(session)
            writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _read_loop(self, reader: asyncio.StreamReader, session: _Session) -> None:
        pending = b""
        while chunk := await reader.read(_READ_SIZE):
            frames, pending = split_requests(pending + chunk)
            if not frames:
                continue
            with self._lock:
                self._requests.extend(frames)
            if len(frames) > 1:
                # Framing/Request: two requests in one read are parsed as a single frame.
                self._violate(f"{len(frames)} requests in one read: send one and wait for its reply")
                await self._send(session, ["--"])
            else:
                await self._send(session, self._answer(session, frames[0][:-1].decode("latin-1")))

    async def _send(self, session: _Session, bodies: _Bodies) -> None:
        if self._held or not bodies:
            return
        for body in bodies:
            session.writer.write(reply(self.scenario.account, body, nul=self._nul))
        await session.writer.drain()

    def _answer(self, session: _Session, text: str) -> _Bodies:
        account = self.scenario.account.strip().zfill(5)
        if text[:1] != "@" or text[1:6].replace(" ", "0") != account:
            # Framing/Request: a V root gets -VU, anything else is dropped.
            return ["-VU"] if text[7:8] == "V" else None
        body = text[6:]
        scripted = self._take_script(body)
        if scripted is not None:
            return scripted
        if body[1:2] != "V" and not session.logged_in:
            if self.scenario.login_required:
                return ["+V"]
            session.logged_in = True
        handler = _HANDLERS.get(body[:3]) or _HANDLERS.get(body[:2])
        return handler(self, session, body) if handler is not None else ["--"]

    def _take_script(self, body: str) -> _Bodies:
        for prefix, queue in self._scripts.items():
            if queue and body.startswith(prefix):
                return list(queue.popleft())
        return None

    def _login(self, session: _Session, body: str) -> _Bodies:
        scenario = self.scenario
        if not scenario.login_allowed:
            session.logged_in = False
            return ["-VA"]
        if scenario.busy or (session.logged_in and scenario.login_required):
            return ["-VB"]
        if body[3:] != scenario.key:
            session.logged_in = False
            return ["-VC"]
        session.logged_in = True
        per_area = "".join(scenario.account.strip().zfill(5) for _ in scenario.areas)
        return [f"+V02{scenario.account.strip().zfill(5)}{per_area}"]

    def _logout(self, session: _Session, body: str) -> _Bodies:
        del body
        session.logged_in = False
        return ["+V"]

    def _keep_alive(self, session: _Session, body: str) -> _Bodies:
        del session, body
        return ["*H"]

    def _zones(self, session: _Session, body: str) -> _Bodies:
        if len(body) > 3:
            pages = wb_pages(self.scenario, body[3:])
            if pages is None:
                return ["--"]
            session.wb_pages = deque(pages)
        if not session.wb_pages:
            session.wb_pages = None
            return [EMPTY_WB]
        return [session.wb_pages.popleft()]

    def _cursor_query(self, session: _Session, body: str) -> _Bodies:
        if session.wb_pages is not None:
            # Framing/Session: ?WA, ?WB and ?WX share per-session cursor state.
            self._violate(f"{body[:3]} sent inside a ?WB scan (before its *WB-)")
        page = wa_page(self.scenario, body[3:]) if body[:3] == "?WA" else None
        return [page] if page is not None else ["--"]

    def _outputs(self, session: _Session, body: str) -> _Bodies:
        del session
        page = wq_page(self.scenario, body[3:])
        return [page] if page is not None else ["--"]


_HANDLERS: Final[dict[str, _Handler]] = {
    "!V2": FakePanel._login,
    "!V0": FakePanel._logout,
    "!H": FakePanel._keep_alive,
    "?WB": FakePanel._zones,
    "?WA": FakePanel._cursor_query,
    "?WX": FakePanel._cursor_query,
    "?WQ": FakePanel._outputs,
}
