"""``CommandDispatcher``: command messages from the broker, run one at a time, one JSON result each.

Per message, in :meth:`CommandDispatcher.submit` (never blocks): a retained message is dropped (it would run
again on every reconnect); a topic level that names no command is dropped (no result topic is built from it);
a full queue answers ``busy``. The single worker then parses the payload. No payload byte is ever logged:
a client may put a user code in it.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Final, final

from .. import DMPPanel
from .client import InboundMessage
from .commands import CommandName, CommandPayloadError, parse_command
from .config import CommandsConfig
from .state import StatePublisher
from .topics import Topics, encode_result

_LOG = logging.getLogger(__name__)
_NAMES: Final = frozenset(CommandName)


class ResultError(StrEnum):
    """The ``error`` of a failed command's result."""

    INVALID_PAYLOAD = "invalid_payload"
    BUSY = "busy"


type Outcome = Mapping[str, object]


def _failed(error: ResultError, **fields: object) -> Outcome:
    return {"ok": False, "error": error.value, **fields}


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
    ) -> None:
        """Create an idle dispatcher (``run`` starts its worker).

        Args:
            panel: The panel the commands drive.
            publisher: Where results are published.
            topics: The bridge's topics.
            config: The ``mqtt.commands`` settings.
            is_available: Whether the panel session is up.
        """
        self._panel, self._publisher, self._topics = panel, publisher, topics
        self._config, self._is_available = config, is_available
        self._queue: asyncio.Queue[tuple[CommandName, bytes]] = asyncio.Queue(config.queue_size)
        self._busy: asyncio.Queue[CommandName] = asyncio.Queue(config.queue_size)

    def submit(self, message: InboundMessage) -> None:
        """Queue one command message (never blocks).

        Args:
            message: A message from the command subscription.
        """
        if message.retain:
            _LOG.warning("MQTT command on %s ignored: retained (it would run again on every reconnect)", message.topic)
            return
        name = self._topics.command_name(message.topic)
        if name not in _NAMES:
            _LOG.warning("MQTT command %r ignored: no such command", (name or "")[:32])
            return
        command = CommandName(name)
        try:
            self._queue.put_nowait((command, message.payload))
        except asyncio.QueueFull:
            if not self._busy.full():
                self._busy.put_nowait(command)

    async def run(self) -> None:
        """Run the worker until cancelled."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._answer_busy())
            while True:
                name, payload = await self._queue.get()
                await self._execute(name, payload)

    async def _answer_busy(self) -> None:
        while True:
            name = await self._busy.get()
            await self._publish(name, None, _failed(ResultError.BUSY))

    async def _execute(self, name: CommandName, payload: bytes) -> None:
        try:
            parse_command(name, payload)
        except CommandPayloadError as exc:
            await self._publish(name, exc.request_id, _failed(ResultError.INVALID_PAYLOAD, field=exc.field))

    async def _publish(self, name: CommandName, request_id: str | None, outcome: Outcome) -> None:
        _LOG.info("mqtt command %s id=%s -> %s", name, request_id, outcome.get("error", "ok"))
        await self._publisher.publish(self._topics.result_topic(name), encode_result(name, request_id, outcome))
