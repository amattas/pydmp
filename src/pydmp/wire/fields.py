"""Request field validators: each renders one argument of a command body to its exact wire text.

Every field rejects anything the reference does not allow with :class:`DMPInvalidParameterError`
(``"<field>: <constraint>"``); the message never contains the offending value, so a key or code cannot
leak through an error. A ``str`` or ``int`` subclass (an enum member included) is first copied to the
exact builtin, so its own ``__eq__``/``__format__`` can neither pass a check nor change the rendered text.
"""

from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, InitVar, dataclass, field
from datetime import date
from typing import Final, Literal, Protocol, final

from ..exceptions import DMPInvalidParameterError

AREA_MAX: Final = 32
"""Largest area number on any XR model (XR550, docs/protocol.md "Panel prerequisites and limits")."""
_KEY_BYTES: Final = 8
_SELECTOR_WIDTH: Final = 3  # "sss", "Dnn" or "Fnn"
_SELECTOR_RANGES: Final = {"D": (1, 96), "F": (1, 20)}
_NOON: Final = 12
_HOURS: Final = 24
_PM_FLAG: Final = 80  # set time !D: 81-91 are 1-11 PM, 92 is noon
RECORD_END: Final = "\x1e"
"""Ends every name in a data reply and in a write row (docs/protocol.md "Framing" > "Reply", "Writes")."""
_ROW_TOKEN: Final = object()

type RowKind = Literal["user", "profile"]
"""A write row's kind: a ``!P=`` user row or a ``!U`` profile row."""


class Field(Protocol):
    """One validated argument of a command template."""

    @property
    def name(self) -> str:
        """Template placeholder the rendered text fills."""
        ...

    def render(self, value: object) -> str:
        """Validate ``value`` and return its exact wire text, the text placed in the template.

        Raises:
            DMPInvalidParameterError: If the value is not allowed.
        """
        ...


def _reject(name: str, constraint: str) -> DMPInvalidParameterError:
    return DMPInvalidParameterError(f"{name}: {constraint}")


def _printable(text: str) -> bool:
    """Whether every character is printable ASCII (0x20-0x7E): no CR, LF, STX or NUL can end or restart a frame."""
    return all(" " <= char <= "~" for char in text)


def _plain_str(value: object) -> str | None:
    """Return ``value`` as an exact ``str``, or ``None`` if it is not a ``str``."""
    return str.__str__(value) if isinstance(value, str) else None


@final
@dataclass(frozen=True, slots=True)
class Digits:
    """A fixed-width decimal number (docs/protocol.md "Framing": parsers never reject a non-digit).

    Attributes:
        name: Template placeholder.
        width: Exact number of digits sent, zero-padded.
        lo: Smallest allowed value.
        hi: Largest allowed value.
    """

    name: str
    width: int
    lo: int
    hi: int

    def __post_init__(self) -> None:
        """Raise ``ValueError`` (a spec definition error, at import) if ``lo..hi`` does not fit ``width``."""
        if not (self.width >= 1 and 0 <= self.lo <= self.hi < 10**self.width):
            raise ValueError(f"{self.name}: bounds do not fit {self.width} digits")

    def render(self, value: object) -> str:
        """Render an ``int`` in ``lo..hi`` (``bool`` excluded) as exactly ``width`` ASCII digits.

        Raises:
            DMPInvalidParameterError: If the value is not an ``int`` in range.
        """
        if not isinstance(value, int) or isinstance(value, bool):
            raise _reject(self.name, "must be an int")
        number = int.__index__(value)
        if not self.lo <= number <= self.hi:
            raise _reject(self.name, f"must be {self.lo}-{self.hi}")
        return f"{number:0{self.width}d}"


@final
@dataclass(frozen=True, slots=True)
class AreaList:
    """Concatenated 2-digit area numbers (docs/protocol.md "Arm ``!C``", "Disarm ``!O``").

    Attributes:
        name: Template placeholder.
        max_area: Largest area number (XR550 capacity); ``00`` matches nothing and there is no
            all-areas form, so areas are 1 to ``max_area``.
    """

    name: str = "areas"
    max_area: int = AREA_MAX

    def __post_init__(self) -> None:
        """Raise ``ValueError`` (a spec definition error, at import) if ``max_area`` is not 1-99."""
        self._area()

    def _area(self) -> Digits:
        return Digits(self.name, 2, 1, self.max_area)

    def render(self, value: object) -> str:
        """Render a non-empty sequence of distinct ``int`` areas as ``"0102…"``, in the given order.

        Raises:
            DMPInvalidParameterError: If the sequence is empty, repeats an area, or holds anything but
                an ``int`` from 1 to ``max_area``.
        """
        if isinstance(value, str | bytes) or not isinstance(value, Sequence) or not value:
            raise _reject(self.name, "must be a non-empty sequence of ints")
        area = self._area()
        rendered = [area.render(number) for number in value]
        if len(set(rendered)) != len(rendered):
            raise _reject(self.name, "must not repeat an area")
        return "".join(rendered)


@final
@dataclass(frozen=True, slots=True)
class Flag:
    """A ``Y``/``N`` flag byte; ``name`` is the template placeholder."""

    name: str

    def render(self, value: object) -> str:
        """Render ``True`` as ``Y`` and ``False`` as ``N``.

        Raises:
            DMPInvalidParameterError: If the value is not a ``bool`` (``None`` included).
        """
        if not isinstance(value, bool):
            raise _reject(self.name, "must be a bool")
        return "Y" if value else "N"


@final
@dataclass(frozen=True, slots=True)
class Choice:
    """One literal out of the closed set ``options``; ``name`` is the template placeholder."""

    name: str
    options: frozenset[str]

    def render(self, value: object) -> str:
        """Return the value if it is one of ``options``.

        Raises:
            DMPInvalidParameterError: If the value is not one of ``options``.
        """
        text = _plain_str(value)
        if text is None or text not in self.options:
            raise _reject(self.name, f"must be one of {', '.join(sorted(self.options))}")
        return text


@final
@dataclass(frozen=True, slots=True)
class OutputSelector:
    """An output selector (docs/protocol.md "Outputs ``?WQ<sss>``", "Outputs ``!Q``").

    An ``int`` output 1-999 renders as 3 digits; a 3-digit string ``"001"``-``"999"``, a door
    ``"D01"``-``"D96"`` and, with ``favorites``, a favorite ``"F01"``-``"F20"`` are sent as given
    (``F50``-``F74``/``F80``-``F99`` alias wireless outputs, ``Gnn`` groups are refused by v213). ``000`` is
    the alarm-silence selector: only the fixed ``!Q000O`` spec sends it. Door control via ``!Q`` is
    [bench] (docs/protocol.md open item 6).

    Attributes:
        name: Template placeholder.
        favorites: Whether ``Fnn`` favorites are accepted (``!Q`` only).
    """

    name: str = "output"
    _: KW_ONLY
    favorites: bool

    def normalise(self, value: int | str) -> str:
        """Return the canonical selector for ``value``: exactly 3 characters, as the panel receives it.

        Args:
            value: An output number 1-999, or a selector string ``"001"``-``"999"``, ``"D01"``-``"D96"`` or
                (with ``favorites``) ``"F01"``-``"F20"``, upper case and exact width.

        Returns:
            The selector, e.g. ``"001"`` for ``1``.

        Raises:
            DMPInvalidParameterError: If the value is none of the allowed selectors.
        """
        return self.render(value)

    def render(self, value: object) -> str:
        """Render an output number, door or favorite selector (see :meth:`normalise`).

        Raises:
            DMPInvalidParameterError: If the value is none of the allowed selectors.
        """
        number = Digits(self.name, 3, 1, 999)
        if isinstance(value, int) and not isinstance(value, bool):
            return number.render(value)
        letters = "DF" if self.favorites else "D"
        text = _plain_str(value)
        if text is None or len(text) != _SELECTOR_WIDTH:
            raise _reject(self.name, "must be an int 1-999 or a 3-character selector")
        if text.isascii() and text.isdigit():
            return number.render(int(text))
        letter, digits = text[0], text[1:]
        if letter not in letters:
            raise _reject(self.name, f"must be 3 digits or {' / '.join(letters)} + 2 digits")
        lo, hi = _SELECTOR_RANGES[letter]
        if not (digits.isascii() and digits.isdigit() and lo <= int(digits) <= hi):
            raise _reject(self.name, f"{letter}nn must be {letter}{lo:02d}-{letter}{hi:02d}")
        return text


@final
@dataclass(frozen=True, slots=True)
class Key8:
    """The remote key as exactly 8 bytes (docs/protocol.md "Login ``!V2``"); ``name`` is the placeholder.

    Trailing spaces are stripped, then the key is right-padded with spaces: a blank key of any length
    becomes 8 spaces. No case conversion.
    """

    name: str = "key"

    def render(self, value: object) -> str:
        """Render the key as exactly 8 characters.

        Raises:
            DMPInvalidParameterError: If the value is not a ``str``, is longer than 8 characters after
                stripping trailing spaces, or holds a character outside 0x20-0x7E (CR or tab included).
        """
        if (text := _plain_str(value)) is None:
            raise _reject(self.name, "must be a str")
        key = text.rstrip(" ")
        if len(key) > _KEY_BYTES:
            raise _reject(self.name, f"must be at most {_KEY_BYTES} characters")
        if not _printable(key):
            raise _reject(self.name, "must be printable ASCII")
        return key.ljust(_KEY_BYTES)


@final
@dataclass(frozen=True, slots=True)
class Text:
    """Caller text of a fixed width, space-padded (docs/protocol.md "Keypad message ``!M<NN><LL><text>``").

    The text is checked for printable ASCII (0x20-0x7E) before anything else, so a CR, LF, STX or NUL never
    reaches the frame ("Framing" > "Request") and no non-ASCII character reaches ``upper()`` (which can
    lengthen it).

    Attributes:
        name: Template placeholder.
        width: Exact number of characters sent.
        upper: Upper-case the text.
        forbidden: Characters refused even though printable (``^`` is the keypad clear sentinel).
    """

    name: str
    width: int
    _: KW_ONLY
    upper: bool = True
    forbidden: str = ""

    def render(self, value: object) -> str:
        """Render a ``str`` of at most ``width`` printable ASCII characters, upper-cased and right-padded with spaces.

        Raises:
            DMPInvalidParameterError: If the value is not a ``str``, holds a character outside 0x20-0x7E or in
                ``forbidden``, or is longer than ``width``.
        """
        if (text := _plain_str(value)) is None:
            raise _reject(self.name, "must be a str")
        if not _printable(text):
            raise _reject(self.name, "must be printable ASCII")
        if set(text) & set(self.forbidden):
            raise _reject(self.name, f"must not contain {' '.join(sorted(set(self.forbidden)))}")
        if len(text) > self.width:
            raise _reject(self.name, f"must be at most {self.width} characters")
        return (text.upper() if self.upper else text).ljust(self.width)


def _row_text(text: str) -> bool:
    """Whether ``text`` is printable ASCII ending in exactly one ``0x1E`` (a write row's only non-printable byte)."""
    return text.endswith(RECORD_END) and _printable(text[: -len(RECORD_END)])


@final
@dataclass(frozen=True, slots=True)
class EncodedRow:
    """One ``!P=`` or ``!U`` write row, made only by :mod:`pydmp.wire.encoders` (docs/protocol.md "Writes").

    Attributes:
        kind: ``"user"`` or ``"profile"``.
        text: The row as sent, its name ending in ``0x1E``; never shown in ``repr`` (it carries obfuscated codes).
    """

    kind: RowKind
    text: str = field(repr=False)
    # Init-only and never stored: dataclasses.replace() cannot carry it over, so a copy cannot swap the text.
    _token: InitVar[object]

    def __post_init__(self, _token: object) -> None:
        """Check the encoder token and the row's bytes.

        Raises:
            TypeError: If the row was not made by an encoder.
            DMPInvalidParameterError: If the text is not printable ASCII ending in one ``0x1E``.
        """
        if _token is not _ROW_TOKEN:
            raise TypeError("an EncodedRow is made only by pydmp.wire.encoders")
        if not _row_text(self.text):
            raise _reject(f"{self.kind} row", "must be printable ASCII ending in one 0x1E")


@final
@dataclass(frozen=True, slots=True)
class Row:
    """A write row of one kind (``!P=``, ``!U``), accepted only as an encoder-made :class:`EncodedRow`.

    There is no raw-string path: an :class:`EncodedRow` checks its bytes when it is made, and :meth:`render`
    checks them again, so ``build`` sends only validated bytes even from a row mutated past its frozen slots.
    ``name`` is the template placeholder, ``kind`` the row kind the field takes.
    """

    name: str
    kind: RowKind

    def render(self, value: object) -> str:
        """Return the row's text.

        Raises:
            DMPInvalidParameterError: If the value is not an :class:`EncodedRow` of ``kind`` whose text is
                printable ASCII ending in one ``0x1E``.
        """
        if not isinstance(value, EncodedRow) or value.kind != self.kind or not _row_text(value.text):
            raise _reject(self.name, f"must be an encoded {self.kind} row")
        return value.text


@final
@dataclass(frozen=True, slots=True)
class Hour12:
    """The ``hh`` of set time ``!D``: a 24-hour clock hour in the panel's 12-hour code.

    ``12`` is midnight, ``01``-``11`` the AM hours, ``92`` noon and ``81``-``91`` the PM hours 1-11 (80 added to
    the 12-hour value), docs/protocol.md "Set time ``!D``".

    Attributes:
        name: Template placeholder.
    """

    name: str

    def render(self, value: object) -> str:
        """Render an ``int`` hour 0-23 (``bool`` excluded) as its two-digit 12-hour code.

        Raises:
            DMPInvalidParameterError: If the value is not an ``int`` in 0-23.
        """
        if not isinstance(value, int) or isinstance(value, bool):
            raise _reject(self.name, "must be an int")
        hour = int.__index__(value)
        if not 0 <= hour < _HOURS:
            raise _reject(self.name, f"must be 0-{_HOURS - 1}")
        twelve = hour % _NOON or _NOON
        return f"{twelve + (_PM_FLAG if hour >= _NOON else 0):02d}"


def calendar_date(rendered: Mapping[str, str]) -> None:
    """Refuse a ``!D`` date that does not exist, or a ``w`` that is not its weekday (Sunday = 1).

    The panel has no range checks and rolls day, month and weekday on (docs/protocol.md "Set time ``!D``").

    Raises:
        DMPInvalidParameterError: If the date does not exist or ``w`` is not its weekday.
    """
    try:
        day = date(2000 + int(rendered["yy"]), int(rendered["month"]), int(rendered["day"]))
    except ValueError:
        raise DMPInvalidParameterError("day: must exist in the month") from None
    if int(rendered["w"]) != day.isoweekday() % 7 + 1:
        raise DMPInvalidParameterError("w: must be the weekday of the date (Sunday = 1)")
