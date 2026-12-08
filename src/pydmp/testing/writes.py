"""Hazardous writes on the fake panel: ``!P=``, ``!U`` and ``!E009`` (docs/protocol.md "Writes (hazardous)").

Rows are read with the fake's own oracle (:func:`pydmp.testing.obfuscation.read_user_row` and the inverse of the
``?U`` renderer), never with :mod:`pydmp.wire`, and change the served scenario. Misuse the panel would choke on is
recorded as a violation: a row that does not fit the layout, more than 6 rows, a missing tail, a profile above
100 or ``000`` (made on read as all-zero, so where a write lands is not established), a private door above 16 (the
wireless mapping is not established), a forgive of user ``0000`` or without its 4 user digits; such a profile is not
stored.

The stored PIN follows the firmware rule with panel feature 6 off **[F]**: the sent PIN is kept only if one of the
user's profiles has menu byte 4 bit 2 set, otherwise it is cleared. Feature 6 (a PIN derived from the code) is not
modelled. The temporary flag is cleared when the row's name is empty or the expiration date's middle 2 digits are
``00`` **[F]**. The read-back of both on a real panel is open item 9 **[bench]**.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Final

from ..model.users import UserCode, UserProfile
from ._profiles import populated, read_profile_row
from .obfuscation import read_user_row
from .scenario import Scenario, fixed_digits

type Violate = Callable[[str], None]

WRITE_ROOTS: Final = ("!P=", "!U", "!E009")
"""Request roots this module answers."""
_RECORD_END: Final = "\x1e"
_MAX_ROWS: Final = 6
_LAST_PROFILE: Final = 100
_BUS_DOORS: Final = 16
_PIN_ALLOWED: Final = 0x04  # menu byte 4 bit 2
_NO_DATE: Final = "000000"


def _rows(body: str, root: str, tail: str, violate: Violate) -> list[str]:
    """Split a write body into its rows; a missing tail or more than 6 rows is a violation."""
    *rows, rest = body[len(root) :].split(_RECORD_END)
    if rest != tail:
        violate(f"{root} without its {tail} tail")
    if len(rows) > _MAX_ROWS:
        violate(f"{root} with {len(rows)} rows (the panel reads 6)")
    return rows[:_MAX_ROWS]


def _write_users(scenario: Scenario, body: str, violate: Violate) -> tuple[list[str], Scenario]:
    users = {user.number: user for user in scenario.users}
    for row in _rows(body, "!P=", "----", violate):
        try:
            user = read_user_row(row, level=scenario.firmware, account=int(scenario.account_digits), key=scenario.key)
        except ValueError:
            violate("!P= row does not fit the ?P= layout")
            continue
        users[user.number] = _committed(scenario.profiles, user)
    return ["+P"], _checked(
        scenario, violate, lambda: replace(scenario, users=tuple(sorted(users.values(), key=_number)))
    )


def _committed(profiles: tuple[UserProfile, ...], user: UserCode) -> UserCode:
    """``user`` as the panel commits it: the PIN rule, and no temporary flag without a name or a middle date cell."""
    if user.temporary and (not user.name or (user.expiration_date or _NO_DATE)[2:4] == "00"):
        user = replace(user, temporary=False)
    allowed = any(p.number in user.profiles and p.menu_options[3] & _PIN_ALLOWED for p in profiles)
    return user if allowed else replace(user, pin="")


def _profile_violation(profile: UserProfile) -> str | None:
    """Why the fake does not store ``profile``, or ``None`` if it does."""
    if profile.number > _LAST_PROFILE:
        return "!U profile above 100 (desynchronises the panel)"
    if profile.number == 0:
        return "!U profile 000 (the panel serves it as all-zero; a write is not established)"
    if any(door > _BUS_DOORS for door in profile.private_doors or ()):
        return "!U private door above 16 (the wireless mapping is not established)"
    return None


def _write_profiles(scenario: Scenario, body: str, violate: Violate) -> tuple[list[str], Scenario]:
    profiles = {profile.number: profile for profile in scenario.profiles}
    for row in _rows(body, "!U", "---", violate):
        try:
            profile = read_profile_row(row, scenario.firmware)
        except ValueError:
            violate("!U row does not fit the ?U layout")
            continue
        reason = _profile_violation(profile)
        if reason is not None:
            violate(reason)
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
        return ["+E"], scenario  # v213's handler emits only +E ("Do not send"); nothing is forgiven here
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
        The reply bodies (``+P``, ``+U`` or ``+E``, the last also for a malformed ``!E009``, as v213 answers) and
        the new scenario.
    """
    if body.startswith("!P="):
        return _write_users(scenario, body, violate)
    if body.startswith("!U"):
        return _write_profiles(scenario, body, violate)
    return _forgive(scenario, body, violate)
