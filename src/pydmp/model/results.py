"""Command results (docs/protocol.md "Arm ``!C``")."""

from dataclasses import dataclass
from typing import final


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FaultedZone:
    """A zone listed in an arm refusal (``-CS`` / ``-CL`` rows).

    Attributes:
        zone: Zone number.
        name: Zone name (the 16-character field, trailing spaces removed).
    """

    zone: int
    name: str


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ArmResult:
    """Outcome of an accepted arm command.

    Attributes:
        areas: The areas the command named, in request order.
        bypassed: The panel armed with zones bypassed (``+CB``).
        forced: The panel armed with zones forced (``+CF``).
    """

    areas: tuple[int, ...]
    bypassed: bool
    forced: bool
