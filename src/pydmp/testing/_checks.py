"""Scenario value checks: names, ranges, hex fields, unique numbers, ``?P=`` users and ``?U`` profiles.

Each check raises ``ValueError`` so a scenario can only describe what a real panel could report
(docs/protocol.md).
"""

from typing import Final

from ..model.users import UserCode, UserProfile

_MAX_NAME: Final = 32
_UPPER_HEX: Final = frozenset("0123456789ABCDEF")
_FILL: Final = "F"
_CODE_DIGITS: Final = 12
_LEGACY_CODE_DIGITS: Final = 10  # below firmware 103 (docs/protocol.md layout table)
_LEGACY_CODE_BELOW: Final = 103
_MAX_AREA: Final = 32
_SCHEDULE_SLOTS: Final = 8
_DOOR_SLOTS: Final = 4
_MAX_BYTE: Final = 0xFF
_MAX_SCHEDULE: Final = 99
_MAX_TRIPLET: Final = 999
_PIN_DIGITS: Final = 6
_PROFILE_SLOTS: Final = 4
_NO_PROFILE: Final = 255


def check_name(name: str) -> None:
    """Reject a name that is not trimmed printable ASCII of at most 32 characters."""
    if len(name) > _MAX_NAME or not all(" " <= char <= "~" for char in name):
        raise ValueError(f"names are at most {_MAX_NAME} printable ASCII characters")
    if name != name.strip(" "):
        raise ValueError("names are trimmed: no leading or trailing spaces")


def check_range(what: str, number: int, low: int, high: int) -> None:
    """Reject ``number`` outside ``low``-``high``."""
    if not low <= number <= high:
        raise ValueError(f"{what} must be {low}-{high}, got {number}")


def check_hex(what: str, text: str, digits: int) -> None:
    """Reject ``text`` that is not exactly ``digits`` uppercase hex digits."""
    if len(text) != digits or not set(text) <= _UPPER_HEX:
        raise ValueError(f"{what} must be {digits} uppercase hex digits")


def check_unique(what: str, keys: list[object]) -> None:
    """Reject duplicate keys."""
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate {what} numbers")


def check_users(users: tuple[UserCode, ...], profiles: tuple[UserProfile, ...], firmware: int) -> None:
    """Validate ``?P=`` users (at ``firmware``) and ``?U`` profiles against the reference's ranges and widths."""
    check_unique("user", [user.number for user in users])
    check_unique("profile", [profile.number for profile in profiles])
    code_digits = _LEGACY_CODE_DIGITS if firmware < _LEGACY_CODE_BELOW else _CODE_DIGITS
    for user in users:
        check_range("user", user.number, 0, 9999)
        check_name(user.name)
        if len(user.code) > code_digits or len(user.pin) > _PIN_DIGITS or not set(user.code + user.pin) <= _UPPER_HEX:
            raise ValueError(f"user code and PIN are at most {code_digits} and 6 uppercase hex digits")
        if user.code.endswith(_FILL) or user.pin.endswith(_FILL):
            raise ValueError("a user code or PIN cannot end in the fill digit F (unused digits are sent as F)")
        if len(user.profiles) > _PROFILE_SLOTS or not all(0 <= number < _NO_PROFILE for number in user.profiles):
            raise ValueError("a user has at most 4 profiles, each 0-254")
    for profile in profiles:
        _check_profile(profile)


def _check_profile(profile: UserProfile) -> None:
    """Validate one ``?U`` profile against the row's fields (docs/protocol.md "``?U<NNN>`` profiles")."""
    check_range("profile", profile.number, 0, 100)
    check_name(profile.name)
    if not all(1 <= area <= _MAX_AREA for area in (*profile.arm_disarm_areas, *profile.access_areas)):
        raise ValueError("profile areas must be 1-32")
    if not all(0 <= option <= _MAX_BYTE for option in profile.menu_options):
        raise ValueError("menu options are 2 hex digits each")
    schedules = profile.schedules
    if len(schedules) > _SCHEDULE_SLOTS or not all(0 <= schedule <= _MAX_SCHEDULE for schedule in schedules):
        raise ValueError("a profile has at most 8 schedules, each 2 digits")
    doors = profile.private_doors or ()
    triplets = (profile.output_group, profile.rearm_delay, profile.inactive_audit_days or 0, *doors)
    if len(doors) > _DOOR_SLOTS or not all(0 <= value <= _MAX_TRIPLET for value in triplets):
        raise ValueError("output group, re-arm delay, audit days and at most 4 private doors are 3 digits each")
