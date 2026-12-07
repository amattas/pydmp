"""Declarative state of the fake panel: account, key, listener options, areas, zones and outputs.

Every value is validated when it is built, so a scenario can only describe what a real panel could
report (docs/protocol.md).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Final

from ..model.snapshot import PanelClock
from ..model.users import UserCode, UserProfile

_MAX_NAME: Final = 32
_UPPER_HEX: Final = frozenset("0123456789ABCDEF")
_FILL: Final = "F"
_MAC_DIGITS: Final = 12
_SERIAL_DIGITS: Final = 8
_MODEL_CHARS: Final = 4
_WS_CHARS: Final = 14
_WS_LETTERS: Final = frozenset("NRT-")
_WS_ITEMS: Final = frozenset({3, 5, 6, 8, 9, 11, 13})
_WX_WIDTHS: Final = (4, 3, 3)
_KEY_BYTES: Final = 8
_ACCOUNT_DIGITS: Final = 5
_ONBOARD_ZONES: Final = 10
_KEYPAD_DEVICES: Final = 16
_ZONES_PER_KEYPAD: Final = 4
_LX_BUS_FIRST: Final = 500
_LX_BUS_LAST: Final = 999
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
_CLOCK_YEARS: Final = (2000, 2099)  # ?EM sends YY only (Get time ?EM)


def _check_name(name: str) -> None:
    if len(name) > _MAX_NAME or not all(" " <= char <= "~" for char in name):
        raise ValueError(f"names are at most {_MAX_NAME} printable ASCII characters")
    if name != name.strip(" "):
        raise ValueError("names are trimmed: no leading or trailing spaces")


def is_zone_number(number: int, devices: int = _KEYPAD_DEVICES) -> bool:
    """Whether a zone with this number can exist (Panel prerequisites and limits).

    Args:
        number: Zone number.
        devices: Keypad-bus devices whose zones count: all 16 by default; a panel has zone slots only for its
            configured device count (docs/protocol.md "``?ZL<NNN>`` one zone / ``?Zl<NNN>`` list").

    Returns:
        True for 1-10 on-board, ``k1``-``k4`` of keypad-bus device ``k`` (1-``devices``) and 500-999 LX-Bus.
    """
    keypad_bus = 1 <= number // 10 <= devices and 1 <= number % 10 <= _ZONES_PER_KEYPAD
    return 1 <= number <= _ONBOARD_ZONES or keypad_bus or _LX_BUS_FIRST <= number <= _LX_BUS_LAST


def _check_range(what: str, number: int, low: int, high: int) -> None:
    if not low <= number <= high:
        raise ValueError(f"{what} must be {low}-{high}, got {number}")


def _check_hex(what: str, text: str, digits: int) -> None:
    if len(text) != digits or not set(text) <= _UPPER_HEX:
        raise ValueError(f"{what} must be {digits} uppercase hex digits")


def _check_unique(what: str, keys: list[object]) -> None:
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate {what} numbers")


ZONE_TYPES_24H: Final = frozenset({"FI", "PN", "EM", "SV", "FV", "AR", "CO"})
"""24-hour-class zone types, listed only in the ``f=Y`` phase of a ``?WB`` scan (Zones ``?WB``)."""
ZONE_TYPES: Final = ZONE_TYPES_24H | {"NT", "DY", "EX", "A1", "A2", "IN", "DB"}
"""Zone type codes of a programmed zone (Programming pages ``?ZL``)."""
ZONE_STATUSES: Final = frozenset("XNLSOM-")
"""``?WB`` zone status characters; ``-`` is the fourth electrical state, which writes nothing."""
OUTPUT_STATES: Final = frozenset("OPSTWat")
"""``?WQ`` output letters (Outputs ``?WQ<sss>``)."""
_OUTPUT_RANGES: Final = ((1, 6), (450, 474), (480, 499), (500, 999))


def fixed_digits(text: str, width: int) -> int | None:
    """Parse a fixed-width ASCII digit field.

    Args:
        text: The field, e.g. ``"015"``.
        width: Its exact width.

    Returns:
        The number, or ``None`` when ``text`` is not exactly ``width`` ASCII digits.
    """
    return int(text) if len(text) == width and text.isascii() and text.isdigit() else None


def selector_key(selector: str) -> tuple[int, int] | None:
    """Parse an output selector into its ``?WQ`` walk key (outputs first, then doors).

    Args:
        selector: ``sss`` (3 digits) or ``Dnn`` (door).

    Returns:
        ``(0, sss)`` or ``(1, nn)``, or ``None`` when the selector is malformed.
    """
    door = selector[:1] == "D"
    number = fixed_digits(selector[1:], 2) if door else fixed_digits(selector, 3)
    return None if number is None else (int(door), number)


@dataclass(frozen=True)
class FakeArea:
    """One enabled area and its ``?WA`` flags.

    Attributes:
        number: Area number, 1-32.
        name: Up to 32 printable ASCII characters, trimmed (docs/protocol.md "Framing").
        armed: ``?WA`` status ``Y`` (``?WB`` header ``A``); otherwise ``N`` (``D``).
        burglary: With ``armed``, status ``B`` (an armed area with a burglary-type zone status bit).
        alarm: ``?WA`` alarm flag ``Y``.
        schedule: ``?WA`` schedule flag ``Y``.
        late: ``?WA`` late flag ``Y``.

    Raises:
        ValueError: If the number is outside 1-32, the name is not trimmed printable ASCII of at most
            32 characters, or ``burglary`` is set on a disarmed area.
    """

    number: int
    name: str
    armed: bool = False
    burglary: bool = False
    alarm: bool = False
    schedule: bool = False
    late: bool = False

    def __post_init__(self) -> None:
        """Validate the area."""
        _check_range("area", self.number, 1, 32)
        _check_name(self.name)
        if self.burglary and not self.armed:
            raise ValueError("status B is an armed status")


@dataclass(frozen=True)
class FakeZone:
    """One programmed zone.

    Attributes:
        number: Zone number: 1-10 on-board, ``k1``-``k4`` for keypad-bus device ``k`` (11-164), or
            500-999 LX-Bus (docs/protocol.md "Panel prerequisites and limits").
        name: Up to 32 printable ASCII characters, trimmed.
        area: The zone's area.
        zone_type: Two-letter type code from :data:`ZONE_TYPES`.
        status: ``?WB`` status character from :data:`ZONE_STATUSES`.

    Raises:
        ValueError: If the number is not a zone number, the area is outside 1-32, the name is invalid
            or the type or status is unknown.
    """

    number: int
    name: str
    area: int = 1
    zone_type: str = "NT"
    status: str = "N"

    def __post_init__(self) -> None:
        """Validate the zone."""
        if not is_zone_number(self.number):
            raise ValueError(f"zone number {self.number} is not on-board, keypad-bus or LX-Bus")
        _check_range("zone area", self.area, 1, 32)
        _check_name(self.name)
        if self.zone_type not in ZONE_TYPES or len(self.status) != 1 or self.status not in ZONE_STATUSES:
            raise ValueError("unknown zone type or status")


@dataclass(frozen=True)
class FakeOutput:
    """One output (``"001"``) or door (``"D01"``).

    Attributes:
        selector: Output 001-006, 450-474, 480-499 or 500-999, or door ``D01``-``D96``.
        name: Up to 32 printable ASCII characters; unnamed outputs give 4-character ``?WQ`` rows.
        state: ``?WQ`` letter from :data:`OUTPUT_STATES`.

    Raises:
        ValueError: If the selector is outside those ranges, or the name or state is invalid.
    """

    selector: str
    name: str = ""
    state: str = "O"

    def __post_init__(self) -> None:
        """Validate the output."""
        key = selector_key(self.selector)
        if key is None:
            raise ValueError("output selector must be 3 digits or D + 2 digits")
        door, number = key
        ranges = ((1, 96),) if door else _OUTPUT_RANGES
        if not any(low <= number <= high for low, high in ranges):
            raise ValueError("output selector is outside the panel's output ranges")
        _check_name(self.name)
        if len(self.state) != 1 or self.state not in OUTPUT_STATES:
            raise ValueError("unknown output state letter")


DEFAULT_AREAS: Final = (FakeArea(1, "PERIMETER"), FakeArea(2, "INTERIOR"))
DEFAULT_ZONES: Final = (
    FakeZone(1, "FRONT DOOR", area=1),
    FakeZone(2, "BACK DOOR", area=1),
    FakeZone(3, "HALL MOTION", area=2),
)
DEFAULT_OUTPUTS: Final = (FakeOutput("001", "SIREN"), FakeOutput("002", "STROBE"), FakeOutput("D01", "STRIKE"))
TEST_USER: Final = UserCode(
    number=1,
    code="1234",
    pin="56",
    profiles=(1,),
    expiration_date="000000",
    start_date="000000",
    active=True,
    send_code_to_locks=False,
    temporary=False,
    name="TEST USER",
)
"""The dedicated test user (the bench panel's is named by ``PYDMP_BENCH_TEST_USER``/``_CODE``/``_PIN``)."""
DEFAULT_PROFILES: Final = (
    UserProfile(
        number=1,
        arm_disarm_areas=(1, 2),
        access_areas=(1, 2),
        output_group=0,
        menu_options=(0xFF, 0xFF, 0x0F, 0x00),
        schedules=(),
        rearm_delay=0,
        inactive_audit_days=0,
        private_doors=(),
        name="MASTER",
    ),
)


DEFAULT_CLOCK: Final = PanelClock(local_time=datetime.fromisoformat("2026-12-04T14:30:05"), weekday=6, offset_code=5)
"""The ``?EM`` clock: Friday 2026-12-04 14:30:05 (weekday 6, Sunday = 1), hour-offset code 05."""


def _check_clock(clock: PanelClock) -> None:
    """Validate a clock ``?EM`` can report: naive, a two-digit year, weekday 1-7 and offset code 0-23."""
    if clock.local_time.tzinfo is not None:
        raise ValueError("the panel clock is naive local time")
    _check_range("clock year", clock.local_time.year, *_CLOCK_YEARS)
    _check_range("clock weekday", clock.weekday, 1, 7)
    _check_range("clock offset code", clock.offset_code, 0, 23)


def _check_users(users: tuple[UserCode, ...], profiles: tuple[UserProfile, ...], firmware: int) -> None:
    """Validate ``?P=`` users (at ``firmware``) and ``?U`` profiles against the reference's ranges and widths."""
    _check_unique("user", [user.number for user in users])
    _check_unique("profile", [profile.number for profile in profiles])
    code_digits = _LEGACY_CODE_DIGITS if firmware < _LEGACY_CODE_BELOW else _CODE_DIGITS
    for user in users:
        _check_range("user", user.number, 0, 9999)
        _check_name(user.name)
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
    _check_range("profile", profile.number, 0, 100)
    _check_name(profile.name)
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


@dataclass(frozen=True)
class Scenario:
    """Panel state served by :class:`pydmp.testing.FakePanel`.

    Attributes:
        account: Panel account, 1-5 digits.
        key: The remote key exactly as the panel compares it: 8 printable ASCII bytes (a shorter key
            is right-padded with spaces by the client, docs/protocol.md "Login ``!V2``").
        areas: Enabled areas.
        zones: Programmed zones; each zone's area must be in ``areas``.
        outputs: Outputs and doors.
        login_required: The listener answers ``+V`` to non-``V`` frames before login; when false the
            first frame logs in implicitly (which mode port 2011 runs is unconfirmed, open item 1
            **[bench]**), and a later ``!V2`` gets the ``+V0`` banner where a logged-in session would
            get ``-VB`` (open item 2 **[bench]**).
        login_allowed: When false every ``!V2`` is answered ``-VA``.
        busy: When true every ``!V2`` is answered ``-VB``.
        firmware: Firmware level of the ``? `` reply (0-999; v213 by default).
        model: Model token of the ``? `` reply (4 printable characters, e.g. ``X150``).
        build_date: Firmware build date of the ``? `` reply.
        data_version: Data version of the ``? `` reply (0-999; 213 in the v213 sample).
        mac: MAC of the ``?ZX1`` reply, 12 uppercase hex digits (the C4 sample by default).
        serial: Serial of the ``?ZX1`` reply, 8 uppercase hex digits.
        system: The 14 characters of the ``?WS`` reply after ``*WS`` (``N``/``R`` normal, ``T`` trouble, ``-``
            not used) at the item positions 3, 5, 6, 8, 9, 11 and 13, ``-`` everywhere else; all items normal
            by default.
        inventory: The ``?WX`` counts the scenario does not model: users and the two unlabelled counts (4, 3
            and 3 digits). The areas and zones counts are always ``len(areas)`` and ``len(zones)`` (counts of
            programmed objects, docs/protocol.md "Inventory ``?WX``").
        users: The ``?P=`` users, rendered at ``firmware`` and obfuscated with ``account`` and ``key``
            (:mod:`pydmp.testing.obfuscation`); the default is :data:`TEST_USER`.
        profiles: The ``?U`` profiles, rendered at ``firmware``.
        clock: The ``?EM`` clock (Get time ``?EM``); ``!D`` is answered ``+D`` and leaves it unchanged (open
            item 6 **[bench]**).
        device_count: Keypad-bus devices (1-16, XR150 preset 8): ``!J`` doors 01..count and 17-96 answer ``+J``,
            others ``-JA`` (Door access ``!J<NN>``; open item 6 **[bench]**); it also bounds the ``?ZL``/``?Zl``
            keypad-bus zone slots and ``?ZF``'s dense device range.
        programming: Raw programming-page rows (without ``0x1E``) in panel order, by page: ``"ZL"`` zones
            (``?ZL``/``?Zl``), ``"Za"`` areas, ``"Zi"`` outputs, ``"ZF"`` devices. Served as given, so a row may
            be malformed on purpose; only its leading number is read.

    Raises:
        ValueError: If the account, key, object numbers, identity fields, clock or device count are invalid.
    """

    account: str = "1"
    key: str = "ABCD1234"
    areas: tuple[FakeArea, ...] = DEFAULT_AREAS
    zones: tuple[FakeZone, ...] = DEFAULT_ZONES
    outputs: tuple[FakeOutput, ...] = DEFAULT_OUTPUTS
    login_required: bool = True
    login_allowed: bool = True
    busy: bool = False
    firmware: int = 213
    model: str = "X150"
    build_date: date = date(2021, 12, 17)
    data_version: int = 213
    mac: str = "000B9402C5A9"
    serial: str = "00035FE1"
    system: str = "---N-NN-NN-N-N"
    inventory: tuple[int, int, int] = (0, 0, 0)
    users: tuple[UserCode, ...] = (TEST_USER,)
    profiles: tuple[UserProfile, ...] = DEFAULT_PROFILES
    clock: PanelClock = DEFAULT_CLOCK
    device_count: int = 8
    programming: Mapping[str, tuple[str, ...]] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        """Validate the scenario."""
        digits = self.account.strip(" ")
        if not (1 <= len(digits) <= _ACCOUNT_DIGITS and digits.isascii() and digits.isdigit()):
            raise ValueError("account must be 1-5 digits")
        if len(self.key) != _KEY_BYTES or not all(" " <= char <= "~" for char in self.key):
            raise ValueError("key must be exactly 8 printable ASCII characters")
        _check_unique("area", [area.number for area in self.areas])
        _check_unique("zone", [zone.number for zone in self.zones])
        _check_unique("output", [output.selector for output in self.outputs])
        if not {zone.area for zone in self.zones} <= {area.number for area in self.areas}:
            raise ValueError("every zone's area must be in areas")
        self._check_reports()
        _check_users(self.users, self.profiles, self.firmware)
        _check_clock(self.clock)
        _check_range("device count", self.device_count, 1, 16)

    def _check_reports(self) -> None:
        """Validate what the panel reports about itself: ``? ``, ``?ZX1``, ``?WS`` and ``?WX``."""
        _check_range("firmware", self.firmware, 0, 999)
        _check_range("data_version", self.data_version, 0, 999)
        if len(self.model) != _MODEL_CHARS or not all(" " <= char <= "~" for char in self.model):
            raise ValueError("model must be 4 printable ASCII characters")
        _check_hex("mac", self.mac, _MAC_DIGITS)
        _check_hex("serial", self.serial, _SERIAL_DIGITS)
        if len(self.system) != _WS_CHARS or not set(self.system) <= _WS_LETTERS:
            raise ValueError("system must be 14 characters of N, R, T and -")
        if any(char != "-" for position, char in enumerate(self.system) if position not in _WS_ITEMS):
            raise ValueError("system positions other than 3, 5, 6, 8, 9, 11 and 13 are always -")
        if len(self.inventory) != len(_WX_WIDTHS):
            raise ValueError("inventory must be 3 counts")
        for count, width in zip(self.inventory, _WX_WIDTHS, strict=True):
            _check_range("inventory count", count, 0, 10**width - 1)

    @property
    def account_digits(self) -> str:
        """The account as the 5 digits of the request and reply headers, e.g. ``"00001"``."""
        return self.account.strip(" ").zfill(5)
