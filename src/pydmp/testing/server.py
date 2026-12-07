"""``FakePanel``: a protocol-accurate DMP panel on a loopback socket, hosted on its own thread.

One instance serves async tests, synchronous code and subprocess-free CLI runs alike. Every rule it
applies is from docs/protocol.md; the module docstrings of :mod:`pydmp.testing` list the interpretations
the reference leaves open. The fake never logs.
"""

import asyncio
import threading
from collections import deque
from collections.abc import Callable
from typing import Final, Self, final

from ._rules import Connection, answer
from .frames import reply, split_requests
from .scenario import Scenario
from .writes import WRITE_ROOTS, apply_write

_HOST: Final = "127.0.0.1"
_CONTROL_TIMEOUT: Final = 5.0
_READ_SIZE: Final = 4096


@final
class FakePanel:
    """A DMP panel that speaks the integrator protocol on ``127.0.0.1``.

    Controls (``script``, ``delay``, ``drop``, ``hold``, ``expire_session``) may be called from any thread and
    take effect before they return; each raises ``TimeoutError`` if the server loop does not run it
    within 5 s. ``requests`` and ``violations`` are thread-safe snapshots.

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
        self._delays: dict[str, float] = {}
        self._held = False
        self._sessions: dict[Connection, asyncio.StreamWriter] = {}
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

        thread = threading.Thread(target=run, name="pydmp-fake-panel", daemon=True)
        thread.start()
        if not ready.wait(_CONTROL_TIMEOUT):
            # The loop still runs in the server thread: stop it there, never close it from here.
            loop.call_soon_threadsafe(loop.stop)
            thread.join(_CONTROL_TIMEOUT)
            if not loop.is_running():
                loop.close()
            raise RuntimeError("fake panel did not start")
        if errors:
            loop.close()
            raise errors[0]
        self._thread, self._loop = thread, loop

    def stop(self) -> None:
        """Close every connection and the server, stop the loop and join the thread (idempotent).

        A later :meth:`start` serves a clean panel: :meth:`hold`, delays and unused scripts are forgotten.

        Raises:
            TimeoutError: If the server loop does not shut down within 5 s.
        """
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._shutdown(), loop).result(_CONTROL_TIMEOUT)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(_CONTROL_TIMEOUT)
            self._loop = self._thread = None
            self._held = False
            self._scripts.clear()
            self._delays.clear()

    def __enter__(self) -> Self:
        """Start the fake.

        Returns:
            The started fake.

        Raises:
            RuntimeError: If the server thread does not come up within 5 s.
            OSError: If the socket cannot be bound.
        """
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop the fake.

        Raises:
            TimeoutError: If the server loop does not shut down within 5 s.
        """
        self.stop()

    def script(self, prefix: str, *replies: str) -> None:
        """Answer the next request whose body starts with ``prefix`` with ``replies``, once.

        Scripts are FIFO per prefix across calls and take precedence over every session rule except
        the account check. All ``replies`` answer one request, in order (e.g.
        ``script("!X001", "*H", "+X")``); no replies means that request gets no answer.

        Args:
            prefix: Start of the request body after ``@AAAAA``, e.g. ``"!X001"``.
            *replies: Reply bodies, e.g. ``"+X"``.

        Raises:
            TimeoutError: If the server loop does not run the control within 5 s.
        """
        self._control(lambda: self._scripts.setdefault(prefix, deque()).append(replies))

    def delay(self, prefix: str, seconds: float) -> None:
        """From now on answer every request whose body starts with ``prefix`` ``seconds`` late (until :meth:`stop`).

        The connection reads nothing else meanwhile, like a panel busy with a slow query (Inventory ``?WX``).

        Args:
            prefix: Start of the request body after ``@AAAAA``, e.g. ``"?WX"``.
            seconds: The delay.

        Raises:
            TimeoutError: If the server loop does not run the control within 5 s.
        """
        self._control(lambda: self._delays.__setitem__(prefix, seconds))

    def drop(self) -> None:
        """Close every client connection now; new connections are still accepted.

        Raises:
            TimeoutError: If the server loop does not run the control within 5 s.
        """
        self._control(self._close_sessions)

    def hold(self) -> None:
        """From now on read and record requests but answer none (until :meth:`stop`).

        Raises:
            TimeoutError: If the server loop does not run the control within 5 s.
        """

        def held() -> None:
            self._held = True

        self._control(held)

    def expire_session(self) -> None:
        """Expire every logged-in session now: send the unsolicited ``+V`` and log it out.

        The idle-expiry ``+V`` is unconfirmed (docs/protocol.md open item 2 **[bench]**).

        Raises:
            TimeoutError: If the server loop does not run the control within 5 s.
        """

        def expire() -> None:
            for session, writer in self._sessions.items():
                if session.logged_in:
                    session.reset()
                    writer.write(reply(self.scenario.account, "+V", nul=self._nul))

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

    def _delay_for(self, body: str) -> float:
        return max((seconds for prefix, seconds in self._delays.items() if body.startswith(prefix)), default=0.0)

    def _violate(self, what: str) -> None:
        with self._lock:
            self._violations.append(what)

    def _close_sessions(self) -> None:
        for writer in self._sessions.values():
            writer.close()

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
        session = Connection()
        self._sessions[session] = writer
        try:
            await self._read_loop(reader, writer, session)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self._sessions.pop(session, None)
            writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _read_loop(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, session: Connection) -> None:
        pending = b""
        while chunk := await reader.read(_READ_SIZE):
            frames, pending = split_requests(pending + chunk)
            if not frames:
                continue
            with self._lock:
                self._requests.extend(frames)
            if len(frames) > 1:
                # Framing/Request: two requests in one read can parse as one frame; the reply is ours.
                self._violate(f"{len(frames)} requests in one read: send one and wait for its reply")
                await self._send(writer, ["--"])
            else:
                text = frames[0][:-1].decode("latin-1")
                bodies = self._answer(session, text)
                await asyncio.sleep(self._delay_for(text[6:]))
                await self._send(writer, bodies)

    async def _send(self, writer: asyncio.StreamWriter, bodies: list[str] | None) -> None:
        if self._held or not bodies:
            return
        # One write per request, so every reply frame to it reaches the client together.
        writer.write(b"".join(reply(self.scenario.account, body, nul=self._nul) for body in bodies))
        await writer.drain()

    def _answer(self, session: Connection, text: str) -> list[str] | None:
        if text[:1] != "@" or text[1:6].replace(" ", "0") != self.scenario.account_digits:
            # Framing/Request: a V root gets -VU, anything else is dropped.
            return ["-VU"] if text[7:8] == "V" else None
        body = text[6:]
        for prefix, queue in self._scripts.items():
            if queue and body.startswith(prefix):
                return list(queue.popleft())
        if body.startswith(WRITE_ROOTS) and (session.logged_in or not self.scenario.login_required):
            # Writes change the served state ("Writes (hazardous)"); before a required login they get +V like any
            # frame, and with no login required the first frame logs the session in.
            session.logged_in = True
            replies, self.scenario = apply_write(self.scenario, body, self._violate)
            return replies
        return answer(self.scenario, session, body, self._violate)
