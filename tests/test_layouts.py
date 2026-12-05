"""Firmware-level row layout selection (spec §3.7): one ``LayoutTable`` per page, no ``if level > N`` branches."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPUnsupportedFirmwareError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.wire.layouts import FieldSpec, LayoutTable, RowLayout

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def _named(name: str, offset: int) -> RowLayout:
    """A row whose number is 3 digits and whose name starts at ``offset`` (test-local, not a shipped page)."""
    return RowLayout(
        name=name,
        length=offset,
        fields=(FieldSpec(name="number", start=0, width=3),),
        named=True,
    )


def _name(fields: Mapping[str, str]) -> str:
    return fields.get("name", "")


# ?U<NNN> profiles: name offset 49 (<= 171), 52 (172-201), 64 (> 201).
_U49, _U52, _U64 = (
    _named("profile-49", 49),
    _named("profile-52", 52),
    _named("profile-64", 64),
)
_PROFILES = LayoutTable(
    name="profiles",
    entries=((range(172), _U49), (range(172, 202), _U52), (range(202, 214), _U64)),
    build=_name,
)
# ?P=<NNNN> user codes: 4-digit user number, name at offset 53 (v191+); the oldest layout pydmp would know
# starts at firmware 103 (10-character code below it).
_P12 = RowLayout(
    name="user-code-12",
    length=53,
    fields=(FieldSpec(name="number", start=0, width=4),),
    named=True,
)
_USER_CODES = LayoutTable(
    name="user_codes", entries=((range(103, 214), _P12),), build=_name
)


@pytest.mark.parametrize(
    ("table", "level", "expected"),
    [
        pytest.param(
            _PROFILES, 171, _U49, id="171-offset-49 (?U<NNN> profiles: <= 171)"
        ),
        pytest.param(
            _PROFILES, 172, _U52, id="172-offset-52 (?U<NNN> profiles: 172-201)"
        ),
        pytest.param(
            _PROFILES, 201, _U52, id="201-offset-52 (?U<NNN> profiles: 172-201)"
        ),
        pytest.param(
            _PROFILES, 202, _U64, id="202-offset-64 (?U<NNN> profiles: > 201)"
        ),
        pytest.param(
            _PROFILES, 999, _U64, id="beyond-newest-is-newest (?U<NNN> profiles)"
        ),
        pytest.param(
            _USER_CODES,
            102,
            None,
            id="below-oldest-raises (?P=<NNNN> user codes: < 103)",
        ),
    ],
)
def test_layout_select(
    table: LayoutTable[str], level: int, expected: RowLayout | None
) -> None:
    firmware = FirmwareLevel(level)
    if expected is None:
        with pytest.raises(DMPUnsupportedFirmwareError) as raised:
            table.select(firmware)
        assert raised.value.level == level
        assert str(level) in str(raised.value)
        return
    assert table.select(firmware) == expected
    # decode() reads the name at the selected layout's offset.
    assert table.decode("1" * expected.length + "FRONT\x1e", firmware) == "FRONT"


@pytest.mark.parametrize(
    "declare",
    [
        pytest.param(
            lambda: LayoutTable(name="t", entries=(), build=_name), id="no-entries"
        ),
        pytest.param(
            lambda: LayoutTable(
                name="t",
                entries=((range(202, 214), _U64), (range(172, 202), _U52)),
                build=_name,
            ),
            id="newest-first (select() would take the oldest as newest)",
        ),
        pytest.param(
            lambda: LayoutTable(
                name="t",
                entries=((range(172, 172), _U52), (range(202, 214), _U64)),
                build=_name,
            ),
            id="empty-range",
        ),
        pytest.param(
            lambda: RowLayout(
                name="r", length=4, fields=(FieldSpec(name="x", start=2, width=5),)
            ),
            id="field-past-length (would be silently truncated)",
        ),
        pytest.param(
            lambda: RowLayout(
                name="r",
                length=4,
                fields=(
                    FieldSpec(name="a", start=0, width=2),
                    FieldSpec(name="a", start=2, width=2),
                ),
            ),
            id="duplicate-field (the later slice would overwrite the earlier)",
        ),
        pytest.param(
            lambda: RowLayout(
                name="r",
                length=2,
                fields=(FieldSpec(name="name", start=0, width=2),),
                named=True,
            ),
            id="name-field-in-named-layout (the 0x1E tail would overwrite it)",
        ),
    ],
)
def test_layout_declaration_rejected(declare: Callable[[], object]) -> None:
    # A declaration slip fails at import time instead of decoding the wrong offsets.
    with pytest.raises(ValueError, match="layout"):
        declare()
