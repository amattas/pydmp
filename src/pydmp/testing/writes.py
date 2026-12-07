"""Hazardous writes on the fake panel: ``!P=``, ``!U`` and ``!E009`` (docs/protocol.md "Writes (hazardous)").

Rows are read with the fake's own oracle (:func:`pydmp.testing.obfuscation.read_user_row` and the inverse of the
``?U`` renderer), never with :mod:`pydmp.wire`, and change the served scenario. Misuse the panel would choke on is
recorded as a violation: a row that does not fit the layout, more than 6 rows, a missing tail, a profile above
100, a forgive of user ``0000`` or without its 4 user digits.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Final

from ..model.users import UserCode, UserProfile
from ._pages import populated
from .obfuscation import read_user_row
from .scenario import Scenario, fixed_digits

type Violate = Callable[[str], None]

WRITE_ROOTS: Final = ("!P=", "!U", "!E009")
"""Request roots this module answers."""
_RECORD_END: Final = "\x1e"
_MAX_ROWS: Final = 6
_LAST_PROFILE: Final = 100
_AUDIT_ABOVE: Final = 171
_DOORS_ABOVE: Final = 201


def _rows(body: str, root: str, tail: str, violate: Violate) -> list[str]:
    """Split a write body into its rows; a missing tail or more than 6 rows is a violation."""
    *rows, rest = body[len(root) :].split(_RECORD_END)
    if rest != tail:
        violate(f"{root} without its {tail} tail")
    if len(rows) > _MAX_ROWS:
        violate(f"{root} with {len(rows)} rows (the panel reads 6)")
    return rows[:_MAX_ROWS]


def _areas(mask: str) -> tuple[int, ...]:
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
        arm_disarm_areas=_areas(row[3:11]),
        access_areas=_areas(row[11:19]),
        output_group=int(row[19:22]),
        menu_options=(int(menu[0:2], 16), int(menu[2:4], 16), int(menu[4:6], 16), int(menu[6:8], 16)),
        schedules=_numbers(row[30:46], 2),
        rearm_delay=int(row[46:49]),
        inactive_audit_days=int(row[49:52]) if audit else None,
        private_doors=_numbers(row[52:64], 3) if doors else None,
        name=row[name_at:],
    )


def _write_users(scenario: Scenario, body: str, violate: Violate) -> tuple[list[str], Scenario]:
    users = {user.number: user for user in scenario.users}
    for row in _rows(body, "!P=", "----", violate):
        try:
            user = read_user_row(row, level=scenario.firmware, account=int(scenario.account_digits), key=scenario.key)
        except ValueError:
            violate("!P= row does not fit the ?P= layout")
            continue
        users[user.number] = user
    return ["+P"], _checked(
        scenario, violate, lambda: replace(scenario, users=tuple(sorted(users.values(), key=_number)))
    )


def _write_profiles(scenario: Scenario, body: str, violate: Violate) -> tuple[list[str], Scenario]:
    profiles = {profile.number: profile for profile in scenario.profiles}
    for row in _rows(body, "!U", "---", violate):
        try:
            profile = read_profile_row(row, scenario.firmware)
        except ValueError:
            violate("!U row does not fit the ?U layout")
            continue
        if profile.number > _LAST_PROFILE:
            violate("!U profile above 100 (desynchronises the panel)")
            continue
        # A profile left unpopulated is rewritten with menu byte 3 = 0x40 and no schedules ("Writes").
        menu = profile.menu_options
        unpopulated = replace(profile, menu_options=(*menu[:2], 0x40, menu[3]), schedules=())
        profiles[profile.number] = profile if populated(profile) else unpopulated
    return ["+U"], _checked(
        scenario, violate, lambda: replace(scenario, profiles=tuple(sorted(profiles.values(), key=_number)))
    )


def _forgive(scenario: Scenario, body: str, violate: Violate) -> tuple[list[str], Scenario]:
    user = fixed_digits(body[6:], 4)
    if user is None or len(body) != len("!E009p0000"):
        violate("!E009 without its 4 user digits")
        return ["--"], scenario  # a fake convention: the firmware's handler reads 4 digits and answers +E
    if user == 0:
        violate("!E009 with user 0000 (clears every user)")
    return ["+E"], replace(scenario, forgiven=(*scenario.forgiven, user))


def _number(record: UserCode | UserProfile) -> int:
    return record.number


def _checked(scenario: Scenario, violate: Violate, written: Callable[[], Scenario]) -> Scenario:
    """The scenario with the written records; a record no real panel could serve is a violation instead."""
    try:
        return written()
    except ValueError as exc:
        violate(f"write left a record the panel cannot serve: {exc}")
        return scenario


def apply_write(scenario: Scenario, body: str, violate: Violate) -> tuple[list[str], Scenario]:
    """Answer one write request and return the scenario it leaves.

    Args:
        scenario: Panel state.
        body: Request after ``@AAAAA``; starts with one of :data:`WRITE_ROOTS`.
        violate: Records a protocol violation.

    Returns:
        The reply bodies (``+P``, ``+U``, ``+E``, or ``--`` for a malformed ``!E009``, a fake convention) and the
        new scenario.
    """
    if body.startswith("!P="):
        return _write_users(scenario, body, violate)
    if body.startswith("!U"):
        return _write_profiles(scenario, body, violate)
    return _forgive(scenario, body, violate)
