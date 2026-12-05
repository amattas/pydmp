"""Request field validators: each renders one argument of a command body to its exact wire text.

Every field rejects anything the reference does not allow with :class:`DMPInvalidParameterError`
(``"<field>: <constraint>"``); the message never contains the offending value, so a key or code cannot
leak through an error.
"""

from dataclasses import dataclass
from typing import Protocol, final

from ..exceptions import DMPInvalidParameterError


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
