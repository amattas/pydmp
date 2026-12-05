"""The 1.x page parsers, moved unchanged in behaviour out of the deleted ``pydmp.protocol``.

Each takes a ``Data.payload`` (the reply body after its root, tail included). PR 8 replaces the ``*WB``
parser, PR 9 the ``*WQ`` parser and PR 12 the ``*P=``/``*U`` parsers, then this module goes.
"""

import logging
from dataclasses import dataclass
from typing import Final

from ...const.responses import (
    AREA_STATUS_ARMED_AWAY,
    AREA_STATUS_ARMED_STAY,
    AREA_STATUS_DISARMED,
    ZONE_STATUS_BYPASSED,
    ZONE_STATUS_LOW_BATTERY,
    ZONE_STATUS_MISSING,
    ZONE_STATUS_NORMAL,
    ZONE_STATUS_OPEN,
    ZONE_STATUS_SHORT,
)
from ...crypto import DMPCrypto
from ...exceptions import DMPInvalidResponseError
from ...profile import UserProfile
from ...user import UserCode

_LOGGER = logging.getLogger(__name__)

RECORD_END: Final = "\x1e"
"""Terminator of every name-carrying row."""
_MIN_STATUS_ITEM: Final = 5
_MIN_USER_ROW: Final = 44
_PROFILE_NAME_AT: Final = 49
_MORE: Final = "----"
_FLAGS: Final = 3
_DATE: Final = 6
_AREA_STATES: Final = frozenset({AREA_STATUS_ARMED_AWAY, AREA_STATUS_DISARMED, AREA_STATUS_ARMED_STAY})
_ZONE_STATES: Final = frozenset(
    {
        ZONE_STATUS_NORMAL,
        ZONE_STATUS_OPEN,
        ZONE_STATUS_SHORT,
        ZONE_STATUS_BYPASSED,
        ZONE_STATUS_LOW_BATTERY,
        ZONE_STATUS_MISSING,
    }
)


@dataclass
class AreaStatus:
    """Area status from a ``*WB`` area header."""

    number: str
    state: str  # 'A','D','S' (or 'unknown')
    name: str


@dataclass
class ZoneStatus:
    """Zone status from a ``*WB`` zone record."""

    number: str
    state: str  # 'N','O','S','X','L','M' (or 'unknown')
    name: str


@dataclass
class StatusResponse:
    """Areas and zones of one ``*WB`` page."""

    areas: dict[str, AreaStatus]
    zones: dict[str, ZoneStatus]


@dataclass
class OutputStatus:
    """One ``*WQ`` output row."""

    number: str
    mode: str  # 'O','P','S','T','W','a','t'
    name: str


@dataclass
class OutputsResponse:
    """Outputs of one ``*WQ`` page."""

    outputs: dict[str, OutputStatus]


@dataclass
class UserCodesResponse:
    """User codes of one ``*P=`` page."""

    users: list[UserCode]
    has_more: bool
    last_number: str | None


@dataclass
class UserProfilesResponse:
    """Profiles of one ``*U`` page."""

    profiles: list[UserProfile]
    has_more: bool
    last_number: str | None


def parse_status(payload: str) -> StatusResponse:
    """Parse a ``*WB`` page: ``A<aaa><state><name>`` area headers and ``L<zzz><state><name>`` zones.

    Args:
        payload: The ``*WB`` reply after its root.

    Returns:
        The areas and zones, keyed by their number field (an unknown state letter reads ``"unknown"``).
    """
    response = StatusResponse(areas={}, zones={})
    for item in payload.split(RECORD_END):
        if len(item) < _MIN_STATUS_ITEM:
            continue
        number, state, name = item[1:4], item[4:5], item[5:].strip()
        if item[0] == "A" and number.strip():
            area = number.strip()
            response.areas[area] = AreaStatus(area, state if state in _AREA_STATES else "unknown", name)
        elif item[0] == "L":
            response.zones[number] = ZoneStatus(number, state if state in _ZONE_STATES else "unknown", name)
    _LOGGER.debug("Parsed status: %d areas, %d zones", len(response.areas), len(response.zones))
    return response


def parse_outputs(payload: str) -> OutputsResponse:
    """Parse a ``*WQ`` page: ``<sss><mode><name>`` rows.

    Args:
        payload: The ``*WQ`` reply after its root.

    Returns:
        The outputs, keyed by their selector.
    """
    rows = (item for item in payload.split(RECORD_END) if len(item) >= _MIN_STATUS_ITEM)
    return OutputsResponse({row[0:3]: OutputStatus(row[0:3], row[3:4], row[4:].strip()) for row in rows})


def _user_tail(tail: str) -> tuple[str | None, str | None, str]:
    """Split the plaintext tail ``[flags(3)][start date(6)][name]`` when it has that shape."""
    flags, start = tail[:_FLAGS], tail[_FLAGS : _FLAGS + _DATE]
    if len(flags) == _FLAGS and all(c in "YN" for c in flags) and len(start) == _DATE and start.isdigit():
        return flags, start, tail[_FLAGS + _DATE :]
    return None, None, tail


def _user_code(plain: str) -> UserCode:
    flags, start_date, name = _user_tail(plain[44:])
    end_date = plain[34:40]
    return UserCode(
        number=plain[0:4],
        code=plain[4:16].split("F", 1)[0],
        pin=plain[16:22].split("F", 1)[0],
        profiles=(plain[22:25], plain[25:28], plain[28:31], plain[31:34]),
        temp_date=end_date,
        exp_date=plain[40:44],
        start_date=start_date,
        end_date=end_date,
        flags=flags,
        active=(flags[0] == "Y") if flags else None,
        temporary=(flags[2] == "Y") if flags else None,
        name=name,
    )


def parse_user_codes(payload: str, crypto: DMPCrypto) -> UserCodesResponse:
    """Parse a ``*P=`` page, de-obfuscating each row.

    Args:
        payload: The ``*P=`` reply after its root.
        crypto: The session's LFSR keystream (account and remote key).

    Returns:
        The user codes, whether the page ended in ``----`` and the last user number.

    Raises:
        DMPInvalidResponseError: If a row cannot be de-obfuscated; the message gives the row's offset in
            ``payload`` and never its content.
    """
    users: list[UserCode] = []
    has_more = False
    offset = 0
    for item in payload.split(RECORD_END):
        start, offset = offset, offset + len(item) + len(RECORD_END)
        if not item:
            continue
        if item.startswith(_MORE):
            has_more = True
            continue
        try:
            plain = crypto.decrypt_string(item)
        except ValueError:
            # The row is obfuscated secret material: the message names its offset only.
            raise DMPInvalidResponseError(f"malformed *P= row at offset {start}") from None
        if len(plain) >= _MIN_USER_ROW:
            users.append(_user_code(plain))
    return UserCodesResponse(users=users, has_more=has_more, last_number=users[-1].number if users else None)


def parse_user_profiles(payload: str) -> UserProfilesResponse:
    """Parse a ``*U`` page.

    Args:
        payload: The ``*U`` reply after its root.

    Returns:
        The profiles, whether the page ended in ``----`` and the last profile number.
    """
    profiles: list[UserProfile] = []
    has_more = False
    for item in payload.split(RECORD_END):
        if not item:
            continue
        if item.startswith(_MORE):
            has_more = True
            continue
        long_row = len(item) >= _PROFILE_NAME_AT
        profiles.append(
            UserProfile(
                number=item[0:3],
                areas_mask=item[3:11],
                access_areas_mask=item[11:19],
                output_group=item[19:22],
                menu_options=item[22:30],
                rearm_delay=item[46:49] if long_row else "",
                name=item[_PROFILE_NAME_AT:] if long_row else item[30:],
            )
        )
    last = profiles[-1].number if profiles else None
    return UserProfilesResponse(profiles=profiles, has_more=has_more, last_number=last)
