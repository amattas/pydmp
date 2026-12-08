"""Panel actions: door access ``!J``, keypad messages ``!M`` and the clock read ``?EM`` (docs/protocol.md)."""

from typing import Final

from ..exceptions import DMPInvalidParameterError
from ..model.snapshot import PanelClock
from ..session.session import Session
from ..wire import registry
from ..wire.pages.system import decode_em_header
from ..wire.spec import CursorGroup
from .core import _PanelCore

_KEYPAD_TEXT: Final = registry.KEYPAD_MESSAGE.fields[-1]


async def read_clock(session: Session) -> PanelClock:
    """Send ``?EMS0000000001`` under the history cursor and decode the clock (one round trip).

    ``?EM`` re-opens the session's event window ("Get time / event history ``?EM`` ``?EI``"), so the read holds
    ``CursorGroup.HISTORY`` and never interleaves with an event-history walk.

    Args:
        session: The logged-in session.

    Returns:
        The panel clock.

    Raises:
        DMPConnectionError: If the connection fails.
        DMPCommandError: If the panel refuses the query.
        DMPInvalidResponseError: If the reply is malformed or answers another command.
    """
    async with session.cursor(CursorGroup.HISTORY):
        data = await session.expect_data(registry.GET_CLOCK.build())
    return decode_em_header(data)[1]


class ActionsMixin(_PanelCore):
    """``door_access()``, ``keypad_message()`` and ``get_clock()`` (normal tier)."""

    async def door_access(self, door: int) -> None:
        """Grant access at a door: ``!J<NN>`` (docs/protocol.md "Door access ``!J<NN>``").

        The ``+J`` and ``-JA`` replies are unconfirmed on a real panel (open item 6 **[bench]**).

        Args:
            door: Door number 1-96 (01..the panel's device count, or 17-96); ``0`` is never sent.

        Raises:
            DMPInvalidParameterError: If the door is not an ``int`` 1-96 (nothing is sent).
            DMPCommandNAKError: If the panel refuses (``-JA``: invalid door).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If the reply answers another command.
        """
        await self._require_session().expect_ack(registry.DOOR_ACCESS.build(door=door))

    async def keypad_message(self, keypad: int, text: str) -> None:
        """Show ``text`` on a keypad, or clear its message with ``""``: ``!M<NN><LL><text>``.

        The text is sent upper-case and space-padded to 16 characters, after its unpadded length ``LL``. The
        panel replies ``+M`` for a keypad number above its device count too, with no effect, so a ``None``
        return does not prove the message was shown (docs/protocol.md "Keypad message ``!M<NN><LL><text>``";
        ``+M`` is open item 6 **[bench]**).

        Args:
            keypad: Keypad number 1-16 (the printer ``00`` and the service destination are not offered).
            text: Up to 16 printable ASCII characters, without ``^`` (the clear sentinel); ``""`` clears.

        Raises:
            DMPInvalidParameterError: If the keypad is not 1-16 or the text is not a ``str``, is longer than 16
                characters, or holds a control or non-ASCII character or ``^`` (nothing is sent).
            DMPCommandNAKError: If the panel refuses the message.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If the reply answers another command.
        """
        if text == "":
            request = registry.KEYPAD_CLEAR.build(keypad=keypad)
        else:
            try:  # the text first, so a bad one is reported as ``text``, not as its derived length ``LL``
                _KEYPAD_TEXT.render(text)
            except DMPInvalidParameterError as exc:
                raise DMPInvalidParameterError(f"{registry.KEYPAD_MESSAGE.name}.{exc}") from exc
            request = registry.KEYPAD_MESSAGE.build(keypad=keypad, length=len(text), text=text)
        await self._require_session().expect_ack(request)

    async def get_clock(self) -> PanelClock:
        """Read the panel clock: ``?EMS0000000001`` (docs/protocol.md "Get time / event history ``?EM`` ``?EI``").

        Returns:
            The panel's local wall-clock time, stored weekday and hour-offset code.

        Raises:
            DMPCommandNAKError: If the panel refuses the query.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If the reply is malformed or answers another command.
        """
        return await read_clock(self._require_session())
