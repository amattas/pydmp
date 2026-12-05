"""Area and zone states: ``StrEnum`` members whose values are the panel's wire letters.

A ``StrEnum`` member is a ``str``, so ``state == "A"`` comparisons and letter-keyed dicts keep working.
"""

from enum import StrEnum, unique

from ..exceptions import DMPInvalidParameterError


@unique
class AreaState(StrEnum):
    """Armed state of an area (docs/protocol.md "Areas ``?WA<aa>``", "Zones ``?WB``").

    The panel reports armed or disarmed only: ``?WA`` status ``Y`` and ``B`` read as :attr:`ARMED`, ``N`` as
    :attr:`DISARMED`; a ``?WB`` area header carries ``A`` or ``D``. Home, Sleep and Away are application
    names for sets of armed areas, never panel states.
    """

    ARMED = "A"
    DISARMED = "D"


@unique
class ZoneState(StrEnum):
    """Status letter of a ``?WB`` zone record (docs/protocol.md "Zones ``?WB``").

    Precedence, as the panel writes the letter: :attr:`BYPASSED` (``X``) wins over everything; otherwise
    the letter follows the electrical state, ``N`` normal (``L`` when its battery is low), ``S`` short,
    ``O`` open (``M`` when the device is missing). A fourth electrical state writes nothing, so the
    reply-buffer filler ``-`` remains: :attr:`UNUSED`.
    """

    NORMAL = "N"
    OPEN = "O"
    SHORT = "S"
    BYPASSED = "X"
    LOW_BATTERY = "L"
    MISSING = "M"
    UNUSED = "-"


def parse_state[S: StrEnum](kind: type[S], value: S | str) -> S:
    """Return ``value`` as a member of the state enum ``kind`` (a member, or its wire letter).

    Args:
        kind: :class:`AreaState` or :class:`ZoneState`.
        value: A member or a wire letter, e.g. ``"X"``.

    Returns:
        The member.

    Raises:
        DMPInvalidParameterError: If ``value`` is not one of ``kind``'s letters.
    """
    try:
        return kind(value)
    except ValueError:
        raise DMPInvalidParameterError(f"{kind.__name__}: not a panel state letter") from None
