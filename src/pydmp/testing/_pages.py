"""``?WB``, ``?WA``, ``?WQ``, ``?P=`` and ``?U`` pagers of the fake panel (docs/protocol.md).

The ``?U`` row reader the fake's ``!U`` handler uses is here too, as the inverse of the ``?U`` renderer.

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
- ``?U`` above 100 is a client violation; the fake truncates the selector to 8 bits and lists nothing for
  101-255 (the panel's reply is not in the reference).
- An unprogrammed zone's ``?ZL`` row writes area ``01`` and ``-`` in every other position after its
  type ``UN``; the reference states only the type.
"""

from typing import Final

from ..model.users import UserProfile
from .frames import page
from .obfuscation import render_user_row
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
_NUMBERED_ROWS: Final = 2
_FOB_ROWS: Final = 2
_HOLIDAY_SLOTS: Final = 20
_EMPTY_HOLIDAY: Final = "A0000"
_LAST_PROFILE: Final = 100
_AUDIT_ABOVE: Final = 171
_DOORS_ABOVE: Final = 201
_PROFILE_ZERO: Final = UserProfile(
    number=0,
    arm_disarm_areas=(),
    access_areas=(),
    output_group=0,
    menu_options=(0, 0, 0, 0),
    schedules=(0,) * 8,
    rearm_delay=0,
    inactive_audit_days=0,
    private_doors=(1, 1, 1, 1),
    name="",
)
"""Profile 000's all-zero record as the panel prints it: ``00`` schedules and a zero door byte as device 001."""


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
    groups = [[_zone_record(zone) for zone in zones if zone.zone_type in ZONE_TYPES_24H]] if args[2:3] == "Y" else []
    for area in sorted(scenario.areas, key=lambda area: area.number):
        listed = [zone for zone in zones if zone.area == area.number and zone.zone_type not in ZONE_TYPES_24H]
        if listed and area_filter in {None, area.number}:
            groups.append([_area_header(area), *(_zone_record(zone) for zone in listed)])
    return [page("WB", group[i : i + _WB_RECORDS], "-") for group in groups for i in range(0, len(group), _WB_RECORDS)]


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
    flags = "".join("Y" if flag else "-" for flag in (area.alarm, area.schedule, area.late))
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
    return page("WX", (), f"1{areas:02d}{zones:03d}{users:04d}{first:03d}000{second:03d}")


def user_page(scenario: Scenario, args: str) -> str | None:
    """Render ``?P=<NNNN>``: up to 2 users from ``NNNN`` inclusive, obfuscated, + the ``----`` fill.

    At most 2 rows per page (docs/protocol.md "``?P=<NNNN>`` user codes": 0..2 rows).

    Args:
        scenario: Panel state.
        args: The arguments after ``?P``.

    Returns:
        The page body, or ``None`` when ``args`` is not ``=`` + 4 digits.
    """
    start = fixed_digits(args[1:], 4) if args[:1] == "=" else None
    if start is None:
        return None
    users = sorted(
        (user for user in scenario.users if user.number >= start),
        key=lambda user: user.number,
    )
    account, level = int(scenario.account_digits), scenario.firmware
    rows = (render_user_row(user, level=level, account=account, key=scenario.key) for user in users[:_NUMBERED_ROWS])
    return page("P=", rows, "----")


def profile_page(scenario: Scenario, args: str) -> str | None:
    """Render ``?U<NNN>``: up to 2 profiles from ``NNN`` (truncated to 8 bits) inclusive + the ``----`` fill.

    A selector whose 8-bit truncation is above 100 gets the empty page. Profile 000 is always listed, as the
    scenario's profile 0 or else the all-zero record (docs/protocol.md "``?U<NNN>`` profiles"); an unpopulated
    profile 1-100 is skipped (:func:`populated`).

    Args:
        scenario: Panel state.
        args: The arguments after ``?U``.

    Returns:
        The page body, or ``None`` when ``args`` is not 3 digits.
    """
    start = fixed_digits(args, 3)
    if start is None:
        return None
    start &= 0xFF
    numbers = {profile.number for profile in scenario.profiles}
    every = (*scenario.profiles, *(() if 0 in numbers else (_PROFILE_ZERO,)))
    listed = (profile for profile in every if start <= profile.number and start <= _LAST_PROFILE and populated(profile))
    profiles = sorted(listed, key=lambda profile: profile.number)
    return page(
        "U",
        (_profile_row(profile, scenario.firmware) for profile in profiles[:_NUMBERED_ROWS]),
        "----",
    )


def populated(profile: UserProfile) -> bool:
    """Whether ``?U`` lists ``profile`` (docs/protocol.md "?U<NNN>"; the output group does not count).

    Profile 0 always; 1-100 when an area mask, menu byte 1 or 2, menu byte 3 or 4 without bit ``0x40``, or the
    audit days is nonzero.
    """
    menu = profile.menu_options
    rights = profile.arm_disarm_areas or profile.access_areas or menu[0] or menu[1]
    return profile.number == 0 or bool(rights or menu[2] & ~0x40 or menu[3] & ~0x40 or profile.inactive_audit_days)


def _mask_areas(mask: str) -> tuple[int, ...]:
    """The areas of an 8-digit mask: least-significant nibble first, each nibble's bits reversed."""
    nibbles = [int(f"{int(char, 16):04b}"[::-1], 2) for char in mask]
    return tuple(4 * digit + bit + 1 for digit, nibble in enumerate(nibbles) for bit in range(4) if nibble >> bit & 1)


def _numbers(text: str, width: int) -> tuple[int, ...]:
    """The cells' numbers; a cell starting ``-`` or of value 0 is none (``!U`` stores it as ``0xFF``)."""
    cells = (text[at : at + width] for at in range(0, len(text), width))
    return tuple(int(cell) for cell in cells if not cell.startswith("-") and int(cell))


def read_profile_row(row: str, level: int) -> UserProfile:
    """Read one ``!U`` row (without its ``0x1E``): the inverse of the fake's ``?U`` renderer.

    Args:
        row: The row as the client sent it.
        level: The panel's firmware level.

    Returns:
        The profile.

    Raises:
        ValueError: If a field does not fit the layout.
    """
    audit = level > _AUDIT_ABOVE
    doors = level > _DOORS_ABOVE
    name_at = 64 if doors else 52 if audit else 49
    if len(row) < name_at:
        raise ValueError("row shorter than its layout")
    menu = row[22:30]
    return UserProfile(
        number=int(row[:3]),
        arm_disarm_areas=_mask_areas(row[3:11]),
        access_areas=_mask_areas(row[11:19]),
        output_group=int(row[19:22]),
        menu_options=(int(menu[0:2], 16), int(menu[2:4], 16), int(menu[4:6], 16), int(menu[6:8], 16)),
        schedules=_numbers(row[30:46], 2),
        rearm_delay=int(row[46:49]),
        inactive_audit_days=int(row[49:52]) if audit else None,
        private_doors=_numbers(row[52:64], 3) if doors else None,
        name=row[name_at:],
    )


def _mask(areas: tuple[int, ...]) -> str:
    """Areas as 8 hex digits, least-significant nibble first, each nibble's bits reversed.

    Bit ``a-1`` is area ``a`` (the bit order is open item 5 **[bench]**).
    """
    value = sum(1 << (area - 1) for area in areas)
    nibbles = ((value >> (4 * digit)) & 0xF for digit in range(8))
    return "".join(f"{int(f'{nibble:04b}'[::-1], 2):X}" for nibble in nibbles)


def _profile_row(profile: UserProfile, level: int) -> str:
    """One ``?U`` row: audit days above level 171, private doors above 201 (docs/protocol.md "?U<NNN>")."""
    menu = "".join(f"{option:02X}" for option in profile.menu_options)
    schedules = "".join(f"{schedule:02d}" for schedule in profile.schedules).ljust(16, "-")
    audit = f"{profile.inactive_audit_days or 0:03d}" if level > _AUDIT_ABOVE else ""
    doors = "".join(f"{door:03d}" for door in profile.private_doors or ()).ljust(12, "0")
    return (
        f"{profile.number:03d}{_mask(profile.arm_disarm_areas)}{_mask(profile.access_areas)}"
        f"{profile.output_group:03d}{menu}{schedules}{profile.rearm_delay:03d}{audit}"
        f"{doors if level > _DOORS_ABOVE else ''}{profile.name}"
    )


_PROGRAMMING: Final = {
    # request root: (scenario page, number width, rows a page, fill); docs/protocol.md "Programming pages".
    "ZL": ("ZL", 3, 1, ""),
    "Zl": ("ZL", 3, 2, "---"),
    "Za": ("Za", 2, 6, "--"),
    "Zi": ("Zi", 3, 3, "----"),
    "ZF": ("ZF", 2, 4, "--"),
    # ?ZG: a 4-byte tail whose last byte is an unlisted group's first output character (here of 000).
    "ZG": ("ZG", 3, 2, "---0"),
}


# ?ZF: dense devices 1..device count (at most 16), then the separate 17-96 table.
_LAST_DENSE_DEVICE: Final = 16
_FIRST_SECONDARY_DEVICE: Final = 17
_LAST_ROW_NUMBER: Final = 999

# ?ZL/?Zl fixed width by firmware level, newest first (docs/protocol.md "Programming pages").
_ZONE_WIDTHS: Final = (
    (213, 98),
    (211, 88),
    (191, 87),
    (181, 86),
    (172, 85),
    (109, 83),
    (1, 82),
)


def _unprogrammed_zone(zone: int, firmware: int) -> str:
    """An unprogrammed zone's ``?ZL`` row: type ``UN``, area ``01``, every other position ``-``, no name."""
    width = next(
        (width for level, width in _ZONE_WIDTHS if firmware >= level),
        _ZONE_WIDTHS[-1][1],
    )
    return f"{zone:03d}UN01".ljust(width, "-")


def programming_page(scenario: Scenario, root: str, args: str) -> str | None:
    """Render a programming page from the scenario's rows, then the page's fill.

    ``?ZL<NNN>`` serves zone ``NNN``'s row, or an unprogrammed (``UN``) row when the scenario has none; a
    number with no zone slot (outside 1-10, ``k1``-``k4`` of the ``device_count`` keypad-bus devices, and
    500-999) serves no row, and ``?Zl`` from one an empty page. ``?Zi<NNN>`` serves rows from output ``NNN``'s
    row, none when ``NNN`` is not listed; its 150-byte budget is modelled as 3 rows, so a re-sent last number
    repeats that row first. ``?ZF<NN>`` follows :func:`_device_rows`. The other pages serve rows numbered from
    ``NNN`` on.

    Args:
        scenario: Panel state.
        root: The page root, ``ZL``, ``Zl``, ``Za``, ``Zi``, ``ZF`` or ``ZG``.
        args: The arguments after the root.

    Returns:
        The page body, or ``None`` when ``args`` is not the page's number width (or ``?ZL000``), or for the
        ``?ZF`` short reply.
    """
    key, width, rows, fill = _PROGRAMMING[root]
    start = fixed_digits(args, width)
    if start is None or (root == "ZL" and not start):
        return None
    listed = scenario.programming.get(key, ())
    numbers = [fixed_digits(row[:width], width) for row in listed]
    if key == "ZL" and not is_zone_number(start, scenario.device_count):
        return page(root, (), fill)
    if root == "ZL":
        served = [row for row, number in zip(listed, numbers, strict=True) if number == start]
        return page(root, served or [_unprogrammed_zone(start, scenario.firmware)], fill)
    if root == "Zi":
        return page(
            root,
            listed[numbers.index(start) :][:rows] if start in numbers else [],
            fill,
        )
    if root == "ZF" and scenario.device_count < start < _FIRST_SECONDARY_DEVICE:
        return None
    high = _page_end(scenario, root, start)
    served = [row for row, number in zip(listed, numbers, strict=True) if start <= (number or 0) <= high]
    return page(root, served[:rows], fill)


def _page_end(scenario: Scenario, root: str, start: int) -> int:
    """The highest row number a page from ``start`` serves.

    ``?ZF`` (docs/protocol.md "``?ZF<NN>`` device setup") from inside a dense range of fewer than 16 devices
    stops at its last device; with all 16 configured it runs on into the separate 17-96 table.
    """
    if root == "ZF" and start <= scenario.device_count < _LAST_DENSE_DEVICE:
        return scenario.device_count
    return _LAST_ROW_NUMBER


def record_page(scenario: Scenario, root: str, args: str) -> str | None:
    """Render a page whose records carry no ``0x1E``: ``?ZK`` key fobs, a ``?ZH`` holiday half or ``?ZQ``.

    ``?ZK<NNN>`` serves up to 2 fixed-width records numbered from ``NNN`` on, then ``---``. ``?ZH1`` serves
    holiday cells 1-20 and any other one-character variant (``?ZH2``) cells 21-40, echoing the variant (an
    unlisted cell reads ``A0000``), no fill; the fake answers a request with no variant or a longer one ``--``,
    which the reference does not state. ``?ZQ`` serves the scenario's one record, no fill.

    Args:
        scenario: Panel state.
        root: The page root, ``ZK``, ``ZH`` or ``ZQ``.
        args: The arguments after the root.

    Returns:
        The page body, or ``None`` when ``args`` is malformed or there is no ``?ZQ`` record.
    """
    listed = scenario.programming.get(root, ())
    if root == "ZK":
        start = fixed_digits(args, 3)
        fobs = [row for row in listed if start is not None and (fixed_digits(row[:3], 3) or 0) >= start]
        return None if start is None else "*ZK" + "".join(fobs[:_FOB_ROWS]) + "---"
    if root == "ZH":
        first = 0 if args == "1" else _HOLIDAY_SLOTS
        cells = (*listed, *(_EMPTY_HOLIDAY,) * (2 * _HOLIDAY_SLOTS))
        return f"*ZH{args}" + "".join(cells[first : first + _HOLIDAY_SLOTS]) if len(args) == 1 else None
    return "*ZQ" + listed[0] if listed and not args else None
