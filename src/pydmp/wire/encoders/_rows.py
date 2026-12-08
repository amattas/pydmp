"""Shared by the row encoders: field rendering without a leaking cause, and placement over a row layout.

Private to :mod:`pydmp.wire.encoders`; nothing here logs, and no message carries a value.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import Final

from ...exceptions import DMPInvalidParameterError, DMPProtocolError
from ..fields import RECORD_END, Digits, Text
from ..layouts import RowLayout
from ..rows import _ROW_TOKEN, EncodedRow, RowKind

_UNUSED: Final = "-"
_NAME_MAX: Final = 32  # "Writes": a row's name is read up to 32 bytes ending at 0x1E


def invalid(field: str, rule: str) -> DMPInvalidParameterError:
    return DMPInvalidParameterError(f"{field}: {rule}")


def render(field: Callable[[object], str], value: object) -> str:
    """Render one value; a field error is re-raised without its cause (no value can leak through it)."""
    try:
        return field(value)
    except DMPInvalidParameterError as exc:
        raise DMPInvalidParameterError(str(exc)) from None


def name_text(field: str, name: str) -> str:
    render(Text(field, _NAME_MAX, upper=False).render, name)
    return name


def slot_cells(field: str, values: Iterable[int], *, slots: int, number: Digits, empty: str) -> str:
    """Render up to ``slots`` numbers, then ``empty`` for each unused slot."""
    cells = [render(number.render, value) for value in values]
    if len(cells) > slots:
        raise invalid(field, f"must hold at most {slots}")
    return "".join(cells) + empty * (slots - len(cells))


def present_fields(layout: RowLayout, values: Mapping[str, object | None], what: str) -> frozenset[str]:
    """The optional fields the layout carries; each must be set exactly when the layout has it."""
    names = {spec.name for spec in layout.fields}
    for key, value in values.items():
        if (key in names) != (value is not None):
            rule = "required" if key in names else "must be None"
            raise invalid(f"{what}.{key}", f"{rule} at this firmware level")
    return frozenset(names & values.keys())


def place(layout: RowLayout, rendered: Mapping[str, str], name: str, kind: RowKind) -> EncodedRow:
    """Lay the rendered fields out at their offsets, unused positions ``-``, then the name and ``0x1E``.

    Raises:
        DMPProtocolError: If the rendered fields do not match the layout's (a layout-table bug).
    """
    chars = [_UNUSED] * layout.length
    if set(rendered) != {spec.name for spec in layout.fields}:
        raise DMPProtocolError(f"{layout.name}: the encoder's fields do not match the layout")
    for spec in layout.fields:
        text = rendered[spec.name]
        if len(text) != spec.width:
            raise DMPProtocolError(f"{layout.name}: {spec.name} rendered to the wrong width")
        chars[spec.start : spec.start + spec.width] = text
    return EncodedRow(kind, "".join(chars) + name + RECORD_END, _ROW_TOKEN)
