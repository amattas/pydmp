"""Pure decoders of the status-scan pages ``*WB``, ``*WA`` and ``*WQ`` (docs/protocol.md "Status queries").

Each takes a ``Data.payload`` (the reply body after its root, tail included) and returns one
:class:`ScanPage`. A malformed record is counted in ``ScanPage.skipped`` and never aborts the page; only a
page without its fixed tail raises. Nothing here logs.
"""

from dataclasses import dataclass
from typing import Final, final

from ...exceptions import DMPInvalidParameterError, DMPInvalidResponseError
from ...model.snapshot import AreaInfo, OutputInfo, ZoneInfo
from ...model.state import AreaState, OutputState, ZoneState
from ..fields import AREA_MAX, OutputSelector

RECORD_END: Final = "\x1e"
"""Terminator of every name-carrying record ("Reply": names end in ``0x1E``)."""

_WB_TAIL: Final = "-"
_WA_TAIL: Final = "--"
_ZONE_MAX: Final = 999
_WB_FIXED: Final = 5  # A|L + 3 digits + status letter
_WA_FIXED: Final = 6  # aa + s + f2 f3 f4
_ZONE_STATES: Final = {state.value: state for state in ZoneState}
_HEADER_STATES: Final = frozenset({AreaState.ARMED.value, AreaState.DISARMED.value})
_WA_STATES: Final = {"N": AreaState.DISARMED, "Y": AreaState.ARMED, "B": AreaState.ARMED}
_FLAG_SET: Final = "Y"
_WQ_TAIL: Final = "---"
_WQ_FIXED: Final = 4  # sss + letter
_WQ_SELECTOR: Final = OutputSelector(favorites=False)  # 001-999 or D01-D96, as ?WQ lists them
_WQ_STATES: Final = {state.value: state for state in OutputState if state is not OutputState.MOMENTARY}


@final
@dataclass(frozen=True, slots=True)
class ScanPage[T]:
    """One decoded scan page.

    Attributes:
        records: The well-formed records, in page order.
        end: The page is the scan's end signal (``*WB-``, ``*WA--``).
        skipped: How many malformed records were dropped.
        resume: ``*WA`` only: the area number of the page's last row whose ``aa`` is readable (1-32),
            malformed rows included, so a walk can go on past a page of bad rows; ``None`` when no row has one.
    """

    records: tuple[T, ...]
    end: bool
    skipped: int = 0
    resume: int | None = None


def _split_records(payload: str, tail: str) -> tuple[list[str], int]:
    """Split a page into its records; an unterminated leftover before the tail counts as one malformed record.

    Raises:
        DMPInvalidResponseError: If the page does not end in ``tail``.
    """
    if not payload.endswith(tail):
        raise DMPInvalidResponseError(f"scan page without its {tail!r} tail ({len(payload)} bytes)")
    *records, leftover = payload[: -len(tail)].split(RECORD_END)
    return records, int(bool(leftover))


def _number(text: str, high: int) -> int | None:
    """``text`` as a number in 1-``high``, or ``None`` unless it is all ASCII digits."""
    if not (text.isascii() and text.isdigit()):
        return None
    number = int(text)
    return number if 1 <= number <= high else None


def _is_area_header(record: str) -> bool:
    """Whether ``record`` is a well-formed ``A`` + area(3) + ``A``|``D`` + name header."""
    return (
        record[:1] == "A"
        and len(record) >= _WB_FIXED
        and _number(record[1:4], AREA_MAX) is not None
        and record[4] in _HEADER_STATES
    )


def _zone_record(record: str) -> ZoneInfo | None:
    """``L`` + zone(3) + status + name as a :class:`ZoneInfo`, or ``None`` when malformed."""
    number = _number(record[1:4], _ZONE_MAX)
    state = _ZONE_STATES.get(record[4:5])
    if record[:1] != "L" or len(record) < _WB_FIXED or number is None or state is None:
        return None
    return ZoneInfo(number=number, name=record[_WB_FIXED:].strip(), state=state)


def decode_wb_page(payload: str) -> ScanPage[ZoneInfo]:
    """Decode one ``*WB`` page (docs/protocol.md "Zones ``?WB``").

    Area headers are consumed, not returned (areas come from ``?WA``). The page ends the scan only when it
    is exactly ``-``; a page whose records were all malformed is not an end page.

    Args:
        payload: The ``*WB`` reply after its root.

    Returns:
        The zones, the end flag and the malformed-record count.

    Raises:
        DMPInvalidResponseError: If the page does not end in ``-``.
    """
    records, skipped = _split_records(payload, _WB_TAIL)
    zones: list[ZoneInfo] = []
    for record in records:
        if _is_area_header(record):
            continue
        if (zone := _zone_record(record)) is None:
            skipped += 1
        else:
            zones.append(zone)
    return ScanPage(tuple(zones), end=payload == _WB_TAIL, skipped=skipped)


def _area_row(row: str) -> AreaInfo | None:
    """``<aa><s><f2><f3><f4><name>`` (the XR150 v213 layout) as an :class:`AreaInfo`, or ``None`` when malformed."""
    number = _number(row[:2], AREA_MAX)
    state = _WA_STATES.get(row[2:3])
    if len(row) < _WA_FIXED or number is None or state is None:
        return None
    in_alarm, in_schedule, late = (flag == _FLAG_SET for flag in row[3:_WA_FIXED])
    return AreaInfo(
        number=number,
        name=row[_WA_FIXED:].strip(),
        state=state,
        in_alarm=in_alarm,
        in_schedule=in_schedule,
        late=late,
    )


def decode_wa_page(payload: str) -> ScanPage[AreaInfo]:
    """Decode one ``*WA`` page (docs/protocol.md "Areas ``?WA<aa>``").

    Status ``N`` reads as disarmed, ``Y`` and ``B`` as armed; a flag is set only by ``Y`` (any other byte,
    such as the reply-buffer filler ``-``, is false). The page ends the loop only when it is exactly ``--``.
    Row layout and flag positions: XR150 v213 **[F]** (docs/protocol.md "Scope": other firmware levels
    return narrower rows; unverified).

    Args:
        payload: The ``*WA`` reply after its root.

    Returns:
        The areas, the end flag, the malformed-row count and the last readable area number.

    Raises:
        DMPInvalidResponseError: If the page does not end in ``--``.
    """
    rows, skipped = _split_records(payload, _WA_TAIL)
    areas = [area for row in rows if (area := _area_row(row)) is not None]
    numbers = [number for row in rows if (number := _number(row[:2], AREA_MAX)) is not None]
    return ScanPage(
        tuple(areas),
        end=payload == _WA_TAIL,
        skipped=skipped + len(rows) - len(areas),
        resume=numbers[-1] if numbers else None,
    )


def _output_row(row: str) -> OutputInfo | None:
    """``<sss><letter><name>`` as an :class:`OutputInfo`, or ``None`` when malformed."""
    selector, state = row[:3], _WQ_STATES.get(row[3:4])
    if state is None:
        return None
    try:
        _WQ_SELECTOR.normalise(selector)
    except DMPInvalidParameterError:
        return None
    number = int(selector) if selector.isdigit() else None
    return OutputInfo(selector=selector, number=number, name=row[_WQ_FIXED:].strip(), state=state)


def decode_wq_page(payload: str) -> ScanPage[OutputInfo]:
    """Decode one ``*WQ`` page (docs/protocol.md "Outputs ``?WQ<sss>``").

    A row is a 3-digit output (001-999) or a door ``D01``-``D96``, a read-back letter (``O P S T W a t``)
    and the name; an unnamed output's row has 4 characters. The page ends the walk only when it is exactly
    ``---``; a page whose rows were all malformed is not an end page.

    Args:
        payload: The ``*WQ`` reply after its root.

    Returns:
        The outputs, the end flag and the malformed-row count.

    Raises:
        DMPInvalidResponseError: If the page does not end in ``---``.
    """
    rows, skipped = _split_records(payload, _WQ_TAIL)
    outputs = [output for row in rows if (output := _output_row(row)) is not None]
    return ScanPage(tuple(outputs), end=payload == _WQ_TAIL, skipped=skipped + len(rows) - len(outputs))
