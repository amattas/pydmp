"""Firmware-level row layouts (spec §3.7): STUB for the red run."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, final

from ..model.snapshot import FirmwareLevel

NEWEST_VERIFIED_LEVEL: Final = 213


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FieldSpec:
    """One fixed-width field."""

    name: str
    start: int
    width: int


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RowLayout:
    """One row layout."""

    name: str
    length: int
    fields: tuple[FieldSpec, ...]
    named: bool = False


def decode_fixed_row(text: str, layout: RowLayout) -> dict[str, str]:
    """Stub."""
    del text, layout
    return {}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LayoutTable[T]:
    """Stub."""

    name: str
    entries: tuple[tuple[range, RowLayout], ...]
    build: Callable[[Mapping[str, str]], T]

    def select(self, level: FirmwareLevel) -> RowLayout:
        """Stub."""
        del level
        return self.entries[0][1]

    def decode(self, text: str, level: FirmwareLevel) -> T:
        """Stub."""
        del text, level
        return self.build({})
