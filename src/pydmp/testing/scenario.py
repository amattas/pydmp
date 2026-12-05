"""Declarative state of the fake panel: account, key, listener options, areas, zones and outputs.

Every value is validated when it is built, so a scenario can only describe what a real panel could
report (docs/protocol.md).
"""

from dataclasses import dataclass
from typing import Final

_MAX_NAME: Final = 32
_KEY_BYTES: Final = 8


def _check_name(name: str) -> None:
    if len(name) > _MAX_NAME or not all(" " <= char <= "~" for char in name):
        raise ValueError(f"names are at most {_MAX_NAME} printable ASCII characters")


def _check_range(what: str, number: int, low: int, high: int) -> None:
    if not low <= number <= high:
        raise ValueError(f"{what} must be {low}-{high}, got {number}")


def _check_unique(what: str, keys: list[object]) -> None:
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate {what} numbers")


@dataclass(frozen=True)
class FakeArea:
    """One enabled area.

    Raises:
        ValueError: If the number is outside 1-32 or the name is not printable ASCII of at most 32
            characters.
    """

    number: int
    name: str
    armed: bool = False

    def __post_init__(self) -> None:
        """Validate the area."""
        _check_range("area", self.number, 1, 32)
        _check_name(self.name)


@dataclass(frozen=True)
class FakeZone:
    """One programmed zone.

    Raises:
        ValueError: If the number is outside 1-999, the area is outside 1-32 or the name is invalid.
    """

    number: int
    name: str
    area: int = 1

    def __post_init__(self) -> None:
        """Validate the zone."""
        _check_range("zone", self.number, 1, 999)
        _check_range("zone area", self.area, 1, 32)
        _check_name(self.name)


@dataclass(frozen=True)
class FakeOutput:
    """One output (``"001"``) or door (``"D01"``).

    Raises:
        ValueError: If the selector is not 3 digits 001-999 or ``D01``-``D96``, or the name is invalid.
    """

    selector: str
    name: str = ""

    def __post_init__(self) -> None:
        """Validate the output."""
        digits = self.selector[1:] if self.selector[:1] == "D" else self.selector
        width, high = (2, 96) if self.selector[:1] == "D" else (3, 999)
        if len(digits) != width or not (digits.isascii() and digits.isdigit()):
            raise ValueError("output selector must be 001-999 or D01-D96")
        _check_range("output", int(digits), 1, high)
        _check_name(self.name)


DEFAULT_AREAS: Final = (FakeArea(1, "PERIMETER"), FakeArea(2, "INTERIOR"))
DEFAULT_ZONES: Final = (
    FakeZone(1, "FRONT DOOR", area=1),
    FakeZone(2, "BACK DOOR", area=1),
    FakeZone(3, "HALL MOTION", area=2),
)
DEFAULT_OUTPUTS: Final = (FakeOutput("001", "SIREN"), FakeOutput("002", "STROBE"))


@dataclass(frozen=True)
class Scenario:
    """Panel state served by :class:`pydmp.testing.FakePanel`.

    Attributes:
        account: Panel account, 1-5 digits.
        key: The remote key exactly as the panel compares it: 8 printable ASCII bytes (a shorter key
            is right-padded with spaces by the client, docs/protocol.md "Login ``!V2``").
        areas: Enabled areas.
        zones: Programmed zones; each zone's area must be in ``areas``.
        outputs: Outputs and doors.
        login_required: The listener answers ``+V`` to non-``V`` frames before login; when false the
            first frame logs in implicitly (which mode port 2011 runs is unconfirmed **[bench]**).
        login_allowed: When false every ``!V2`` is answered ``-VA``.
        busy: When true every ``!V2`` is answered ``-VB``.

    Raises:
        ValueError: If the account, key or object numbers are invalid.
    """

    account: str = "1"
    key: str = "ABCD1234"
    areas: tuple[FakeArea, ...] = DEFAULT_AREAS
    zones: tuple[FakeZone, ...] = DEFAULT_ZONES
    outputs: tuple[FakeOutput, ...] = DEFAULT_OUTPUTS
    login_required: bool = True
    login_allowed: bool = True
    busy: bool = False

    def __post_init__(self) -> None:
        """Validate the scenario."""
        digits = self.account.strip(" ")
        if not (1 <= len(digits) <= 5 and digits.isascii() and digits.isdigit()):
            raise ValueError("account must be 1-5 digits")
        if len(self.key) != _KEY_BYTES or not all(" " <= char <= "~" for char in self.key):
            raise ValueError("key must be exactly 8 printable ASCII characters")
        _check_unique("area", [area.number for area in self.areas])
        _check_unique("zone", [zone.number for zone in self.zones])
        _check_unique("output", [output.selector for output in self.outputs])
        if not {zone.area for zone in self.zones} <= {area.number for area in self.areas}:
            raise ValueError("every zone's area must be in areas")
