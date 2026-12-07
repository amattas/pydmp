"""``CommandDispatcher``: command messages from the broker, run one at a time, one JSON result each.

Per message, in :meth:`CommandDispatcher.submit` (never blocks): a message delivered with the retain flag (a
replay from the broker's retained store at subscribe or reconnect) is dropped, since it would run again on every
reconnect; a retained publish delivered live arrives with the flag cleared and runs once. A topic level that
names no command is dropped (no result topic is built from it); a full queue answers ``busy``. The single worker then parses the payload and calls the bound ``DMPPanel``
method, which builds and checks the request. The worker plus the session's wire lock keep one request on the
wire at a time (docs/protocol.md "Framing"). No payload byte is ever logged: a client may put a user code in
it, and a result carries structured fields only, never an exception's text.
"""

import asyncio
import inspect
import logging
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Final, final

from .. import (
    ArmResult,
    DMPArmRefusedError,
    DMPCommandNAKError,
    DMPCommandRejectedError,
    DMPError,
    DMPHazardousDisabledError,
    DMPInvalidParameterError,
    DMPPanel,
)
from ..safety import Tier, is_sensitive, tier_of
from .client import InboundMessage
from .commands import (
    BINDINGS,
    CommandName,
    CommandPayloadError,
    Invocation,
    PanelCall,
    PanelResult,
    parse_command,
    request_id_of,
)
from .config import CommandsConfig
from .payloads import encode_result
from .state import StatePublisher
from .topics import Topics

_LOG = logging.getLogger(__name__)
_NAMES: Final = frozenset(CommandName)


class ResultError(StrEnum):
    """The ``error`` of a failed command's result."""

    INVALID_PAYLOAD = "invalid_payload"
    HAZARDOUS_DISABLED = "hazardous_disabled"
    NAK = "nak"
    REJECTED = "rejected"
    UNAVAILABLE = "unavailable"
    BUSY = "busy"


type Outcome = Mapping[str, object]


def _failed(error: ResultError, **fields: object) -> Outcome:
    return {"ok": False, "error": error.value, **fields}


def _succeeded(result: PanelResult) -> Outcome:
    if not isinstance(result, ArmResult):
        return {"ok": True}
    ack = "+CB" if result.bypassed else "+CF" if result.forced else "+C"  # docs/protocol.md "Arm !C" replies
    return {"ok": True, "ack": ack}


def _refused(exc: DMPError) -> Outcome:
    """The result of a panel method that raised (docs/protocol.md "Status tokens")."""
    if isinstance(exc, DMPArmRefusedError):
        zones = [{"zone": zone.zone, "name": zone.name} for zone in exc.faulted_zones]
        return _failed(ResultError.NAK, code=f"-{exc.code}", text=exc.text, faulted_zones=zones)
    if isinstance(exc, DMPCommandNAKError):
        return _failed(ResultError.NAK, code=f"-{exc.code}", text=exc.text)
    if isinstance(exc, DMPCommandRejectedError):
        return _failed(ResultError.REJECTED)
    if isinstance(exc, DMPInvalidParameterError):  # a range or width the method's CommandSpec.build refused
        return _failed(ResultError.INVALID_PAYLOAD)
    if isinstance(exc, DMPHazardousDisabledError):
        return _failed(ResultError.HAZARDOUS_DISABLED)
    _LOG.warning("MQTT command not carried out: %s", type(exc).__name__)  # connection lost, timeout, bad reply
    return _failed(ResultError.UNAVAILABLE)


@final
class CommandDispatcher:
    """Queue command messages and run them one at a time through the panel's public methods."""

    def __init__(
        self,
        *,
        panel: DMPPanel,
        publisher: StatePublisher,
        topics: Topics,
        config: CommandsConfig,
        is_available: Callable[[], bool],
        on_success: Callable[[], None] | None = None,
    ) -> None:
        """Create an idle dispatcher (``run`` starts its worker).

        Args:
            panel: The panel the commands drive.
            publisher: Where results are published.
            topics: The bridge's topics.
            config: The ``mqtt.commands`` settings.
            is_available: Whether the panel session is up.
            on_success: Called after each command the panel accepted (the bridge then refreshes its state).

        Raises:
            TypeError: If a binding names a ``@sensitive`` member (its result carries secrets: never published).
        """
        sensitive = sorted(b.method for b in BINDINGS.values() if is_sensitive(inspect.getattr_static(panel, b.method)))
        if sensitive:
            raise TypeError(f"MQTT bindings target @sensitive members: {', '.join(sensitive)}")
        self._panel, self._publisher, self._topics = panel, publisher, topics
        self._hazardous, self._is_available, self._on_success = config.hazardous, is_available, on_success
        self._queue: asyncio.Queue[tuple[CommandName, bytes]] = asyncio.Queue(config.queue_size)
        self._busy: asyncio.Queue[tuple[CommandName, str | None]] = asyncio.Queue(config.queue_size)
        self._running: asyncio.Future[PanelResult] | None = None

    def submit(self, message: InboundMessage) -> None:
        """Queue one command message (never blocks).

        Args:
            message: A message from the command subscription.
        """
        name = self._topics.command_name(message.topic)
        if message.retain:  # the level is publisher text: logged escaped and cut, like an unknown name
            _LOG.warning("MQTT command %r ignored: retained (it would run again on every reconnect)", (name or "")[:32])
            return
        if name not in _NAMES:
            _LOG.warning("MQTT command %r ignored: no such command", (name or "")[:32])
            return
        command = CommandName(name)
        try:
            self._queue.put_nowait((command, message.payload))
        except asyncio.QueueFull:
            if not self._busy.full():  # beyond that, a flood is dropped unanswered
                self._busy.put_nowait((command, request_id_of(message.payload)))

    async def run(self) -> None:
        """Run the worker until cancelled; a command already sent to the panel finishes (see :attr:`in_flight`)."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._answer_busy())
            while True:
                name, payload = await self._queue.get()
                request_id, outcome = await self._execute(name, payload)
                await self._publish(name, request_id, outcome)

    @property
    def in_flight(self) -> asyncio.Future[PanelResult] | None:
        """The panel call a cancelled :meth:`run` may have left running (the bridge's shutdown ends it first)."""
        return self._running

    async def _answer_busy(self) -> None:
        while True:
            name, request_id = await self._busy.get()
            await self._publish(name, request_id, _failed(ResultError.BUSY))

    async def _execute(self, name: CommandName, payload: bytes) -> tuple[str | None, Outcome]:
        try:
            parsed = parse_command(name, payload)
        except CommandPayloadError as exc:
            return exc.request_id, _failed(ResultError.INVALID_PAYLOAD, field=exc.field)
        if not self._is_available():
            return parsed.request_id, _failed(ResultError.UNAVAILABLE)
        method_name = BINDINGS[name].method
        # The gate reads the member the call below resolves, and invoke gets only that bound method: a binding
        # cannot run another member than the one checked. Runs before any byte (set_clock's ?EM read included).
        if tier_of(inspect.getattr_static(self._panel, method_name)) is not Tier.NORMAL and name not in self._hazardous:
            return parsed.request_id, _failed(ResultError.HAZARDOUS_DISABLED)
        return parsed.request_id, await self._call(name, parsed.invoke, getattr(self._panel, method_name))

    async def _call(self, name: CommandName, invoke: Invocation, method: PanelCall) -> Outcome:
        # Shielded: a request whose caller is cancelled closes the session (fail-closed); the bridge's shutdown ends it.
        self._running = asyncio.ensure_future(invoke(method))
        try:
            result = await asyncio.shield(self._running)
        except DMPError as exc:
            return _refused(exc)
        except Exception:  # noqa: BLE001 - task boundary: one bad command must not stop the worker
            _LOG.exception("mqtt command %s failed", name)
            return _failed(ResultError.UNAVAILABLE)
        if self._on_success is not None:
            self._on_success()
        return _succeeded(result)

    async def _publish(self, name: CommandName, request_id: str | None, outcome: Outcome) -> None:
        _LOG.info("mqtt command %s id=%s -> %s", name, request_id, outcome.get("error", "ok"))
        await self._publisher.publish(self._topics.result_topic(name), encode_result(name, request_id, outcome))
