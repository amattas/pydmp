"""Request field validators: each renders one argument of a command body to its exact wire text.

Every field rejects anything the reference does not allow with :class:`DMPInvalidParameterError`
(``"<field>: <constraint>"``); the message never contains the offending value, so a key or code cannot
leak through an error.
"""

from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass
from typing import Final, Protocol, final

from ..exceptions import DMPInvalidParameterError

AREA_MAX: Final = 32
"""Largest area number on any XR model (XR550, docs/protocol.md "Panel prerequisites and limits")."""
_KEY_BYTES: Final = 8


class Field(Protocol):
    """One validated argument of a command template."""

    @property
    def name(self) -> str:
        """Template placeholder the rendered text fills."""
        ...

    def render(self, value: object) -> str:
        """Validate ``value`` and return its exact wire text.

        Args:
            value: The caller's value.

        Returns:
            The text placed in the template.

        Raises:
            DMPInvalidParameterError: If the value is not allowed.
        """
        ...


def _reject(name: str, constraint: str) -> DMPInvalidParameterError:
    return DMPInvalidParameterError(f"{name}: {constraint}")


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

    def render(self, value: object) -> str:
        """Render ``value`` as exactly ``width`` ASCII digits.

        Args:
            value: An ``int`` (``bool`` is rejected) in ``lo..hi``.

        Returns:
            The zero-padded digits.

        Raises:
            DMPInvalidParameterError: If the value is not an ``int`` in range.
        """
        if not isinstance(value, int) or isinstance(value, bool):
            raise _reject(self.name, "must be an int")
        if not self.lo <= value <= self.hi:
            raise _reject(self.name, f"must be {self.lo}-{self.hi}")
        return f"{value:0{self.width}d}"


@final
@dataclass(frozen=True, slots=True)
class AreaList:
    """Concatenated 2-digit area numbers (docs/protocol.md "Arm ``!C``", "Disarm ``!O``").

    Attributes:
        name: Template placeholder.
        max_area: Largest area number (XR550 capacity, "Panel prerequisites and limits").
    """

    name: str = "areas"
    max_area: int = AREA_MAX

    def render(self, value: object) -> str:
        """Render the areas as ``"0102…"``.

        Args:
            value: A sequence of area numbers.

        Returns:
            The concatenated 2-digit numbers.
        """
        if not isinstance(value, Sequence):
            raise _reject(self.name, "must be a sequence of ints")
        return "".join(f"{area:02d}" for area in value)


@final
@dataclass(frozen=True, slots=True)
class Flag:
    """A ``Y``/``N`` flag byte.

    Attributes:
        name: Template placeholder.
    """

    name: str

    def render(self, value: object) -> str:
        """Render ``value`` as ``Y`` or ``N``.

        Args:
            value: The flag.

        Returns:
            ``"Y"`` or ``"N"``.
        """
        return "Y" if value else "N"


@final
@dataclass(frozen=True, slots=True)
class Choice:
    """One literal out of a closed set.

    Attributes:
        name: Template placeholder.
        options: The allowed literals.
    """

    name: str
    options: frozenset[str]

    def render(self, value: object) -> str:
        """Return ``value`` unchanged.

        Args:
            value: One of ``options``.

        Returns:
            The literal.
        """
        return str(value)


@final
@dataclass(frozen=True, slots=True)
class OutputSelector:
    """An output selector (docs/protocol.md "Outputs ``?WQ<sss>``", "Outputs ``!Q``").

    Attributes:
        name: Template placeholder.
        favorites: Whether ``Fnn`` favorites are accepted (``!Q`` only).
    """

    name: str = "output"
    _: KW_ONLY
    favorites: bool

    def render(self, value: object) -> str:
        """Render an output number as 3 digits; a door or favorite selector is returned as given.

        Args:
            value: An output number or a ``Dnn``/``Fnn`` selector.

        Returns:
            The selector text.
        """
        return f"{value:03d}" if isinstance(value, int) else str(value)


@final
@dataclass(frozen=True, slots=True)
class Key8:
    """The remote key as exactly 8 bytes (docs/protocol.md "Login ``!V2``").

    Attributes:
        name: Template placeholder.
    """

    name: str = "key"

    def render(self, value: object) -> str:
        """Strip trailing spaces and right-pad the key with spaces to 8 characters.

        Args:
            value: The remote key.

        Returns:
            The 8-character key.
        """
        return str(value).rstrip(" ").ljust(_KEY_BYTES)
