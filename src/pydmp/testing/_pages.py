"""``?WB``, ``?WA`` and ``?WQ`` pagers of the fake panel (docs/protocol.md "Status queries").

Interpretations where the reference is approximate or unconfirmed:

- ``?WB`` pages split at 11 records and at group boundaries (the 24-hour phase, then each area); the
  "about 144 bytes" page budget is not modelled. An area header is not repeated on the area's next
  page. 24-hour-class zones are listed only in the ``f=Y`` phase.
- ``?WA`` flags that are not set are ``-`` (unwritten reply-buffer bytes), not ``N``.
- ``?WB`` with a start zone no zone can have (for example ``015``, keypad-bus ``k5``) is an invalid
  zone and returns the empty page, like ``000``; an unprogrammed but possible zone number is a lower
  bound.
- ``?WQ`` re-sent with the last selector restarts at that selector, so its first row repeats (open
  item 4 **[bench]**).
"""

from typing import Final

from .frames import page
from .scenario import (
    ZONE_TYPES_24H,
    FakeArea,
    FakeOutput,
    FakeZone,
    Scenario,
    fixed_digits,
    is_zone_number,
    selector_key,
)

EMPTY_WB: Final = page("WB", (), "-")
"""``*WB-``: the only end-of-list signal of a ``?WB`` scan."""

_WB_RECORDS: Final = 11
_WA_ROWS: Final = 10
_WQ_ROWS: Final = 11


def _zone_record(zone: FakeZone) -> str:
    return f"L{zone.number:03d}{zone.status}{zone.name}"


def _area_header(area: FakeArea) -> str:
    return f"A{area.number:03d}{'A' if area.armed else 'D'}{area.name}"


def wb_pages(scenario: Scenario, args: str) -> list[str] | None:
    """Render the whole ``?WB<aa|**><f><zzz>`` scan as page bodies, end page excluded.

    Args:
        scenario: Panel state.
        args: The seed arguments after ``?WB``.

    Returns:
        The data pages in order (empty for ``zzz`` = ``000`` or an invalid or non-numeric zone), or
        ``None`` when the area selector is malformed.
    """
    area_filter = None if args[:2] == "**" else fixed_digits(args[:2], 2)
    start = fixed_digits(args[3:], 3)
    if args[:2] != "**" and area_filter is None:
        return None
    if not start or not is_zone_number(start):
        return []
    zones = sorted(
        (zone for zone in scenario.zones if zone.number >= start),
        key=lambda zone: zone.number,
    )
    groups = (
        [[_zone_record(zone) for zone in zones if zone.zone_type in ZONE_TYPES_24H]]
        if args[2:3] == "Y"
        else []
    )
    for area in sorted(scenario.areas, key=lambda area: area.number):
        listed = [
            zone
            for zone in zones
            if zone.area == area.number and zone.zone_type not in ZONE_TYPES_24H
        ]
        if listed and area_filter in {None, area.number}:
            groups.append(
                [_area_header(area), *(_zone_record(zone) for zone in listed)]
            )
    return [
        page("WB", group[i : i + _WB_RECORDS], "-")
        for group in groups
        for i in range(0, len(group), _WB_RECORDS)
    ]


def wa_page(scenario: Scenario, args: str) -> str | None:
    """Render ``?WA<aa>``: up to 10 areas from ``aa`` + ``--``.

    Args:
        scenario: Panel state.
        args: The arguments after ``?WA``.

    Returns:
        The page body, or ``None`` when ``aa`` is not 2 digits (there is no bare ``?WA``).
    """
    start = fixed_digits(args, 2)
    if start is None:
        return None
    areas = sorted(
        (area for area in scenario.areas if area.number >= start),
        key=lambda area: area.number,
    )
    return page("WA", (_area_row(area) for area in areas[:_WA_ROWS]), "--")


def _area_row(area: FakeArea) -> str:
    status = ("B" if area.burglary else "Y") if area.armed else "N"
    flags = "".join(
        "Y" if flag else "-" for flag in (area.alarm, area.schedule, area.late)
    )
    return f"{area.number:02d}{status}{flags}{area.name}"


def wq_page(scenario: Scenario, args: str) -> str | None:
    """Render ``?WQ<sss|Dnn>``: up to 11 outputs from the selector inclusive, in walk order + ``---``.

    Args:
        scenario: Panel state.
        args: The arguments after ``?WQ``.

    Returns:
        The page body (``*WQ---`` for bare ``?WQ`` and ``?WQ000``), or ``None`` for a malformed
        selector.
    """
    if args in {"", "000"}:
        return page("WQ", (), "---")
    start = selector_key(args)
    if start is None:
        return None
    outputs = sorted(
        (output for output in scenario.outputs if _walk_key(output) >= start),
        key=_walk_key,
    )
    return page("WQ", (_output_row(output) for output in outputs[:_WQ_ROWS]), "---")


def _walk_key(output: FakeOutput) -> tuple[int, int]:
    return selector_key(output.selector) or (
        0,
        0,
    )  # never None: FakeOutput validated the selector


def _output_row(output: FakeOutput) -> str:
    return f"{output.selector}{output.state}{output.name}"


def version_reply(scenario: Scenario) -> str:
    """Render ``? ``: version, a space suffix, model, ``MM/DD/YY`` build date, data version and a space.

    The data version is its own field (213 in the v213 sample ``* 213 X15012/17/21213 ``).

    Args:
        scenario: Panel state.

    Returns:
        The reply body.
    """
    built = f"{scenario.build_date:%m/%d/%y}"
    return page(
        " ",
        (),
        f"{scenario.firmware:03d} {scenario.model}{built}{scenario.data_version:03d} ",
    )


def identity_reply(scenario: Scenario) -> str:
    """Render ``?ZX1``: ``*ZX1`` + 12 uppercase hex MAC + 8 uppercase hex serial.

    Args:
        scenario: Panel state.

    Returns:
        The reply body.
    """
    return page("ZX1", (), scenario.mac + scenario.serial)


def inventory_reply(scenario: Scenario) -> str:
    """Render ``?WX``: ``*WX1`` + areas(2) + zones(3) + users(4) + count(3) + ``000`` + count(3).

    Args:
        scenario: Panel state.

    Returns:
        The reply body.
    """
    users, first, second = scenario.inventory
    areas, zones = len(scenario.areas), len(scenario.zones)
    return page(
        "WX", (), f"1{areas:02d}{zones:03d}{users:04d}{first:03d}000{second:03d}"
    )
