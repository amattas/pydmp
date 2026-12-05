"""``parse_s3_message``: sub-messages and code enums per docs/protocol.md "Realtime events (Serial 3 / PC Log)".

Messages are built as the listener splits a body on ``\\``: the definition, the ``LLL`` length, then each
``\\``-terminated sub-message (``t "XX`` type, ``z ddd"NAME`` zone, ``a ddd"NAME`` area, ``u ddddd"NAME`` user,
``v ddd"NAME`` device, ``e…`` qualifiers).
"""

import pytest

from pydmp.const import (
    DMPAccessEvent,
    DMPArmingEvent,
    DMPEquipmentEvent,
    DMPEventType,
    DMPHolidayEvent,
    DMPRealTimeStatusEvent,
    DMPScheduleEvent,
    DMPServiceUserEvent,
    DMPUserCodeEvent,
    DMPZoneEvent,
)
from pydmp.events.model import S3Message
from pydmp.events.parser import parse_s3_message


def _msg(definition: str, type_code: str | None, *subs: str) -> S3Message:
    """A message whose fields are the definition, a ``LLL`` element and ``subs``, as the listener splits them."""
    fields = [definition, "000", *subs, ""]
    return S3Message(account="00001", definition=definition, type_code=type_code, fields=fields, raw="\\".join(fields))


ParserCase = tuple[str, S3Message, str | None, dict[str, object]]

PARSE_CASES: list[ParserCase] = [
    (
        "zone-alarm",
        _msg("Za", "BU", 't "BU', 'z 001"Front'),
        "Za",
        {"code_enum": DMPZoneEvent.BURGLARY, "zone": "001", "zone_name": "Front", "zone_number": 1},
    ),
    ("user-code", _msg("Zu", "AD", 't "AD', 'u 00123"USER'), "Zu", {"code_enum": DMPUserCodeEvent.ADDED}),
    ("schedule", _msg("Zl", "PE", 't "PE'), "Zl", {"code_enum": DMPScheduleEvent.PERMANENT}),
    ("holiday", _msg("Zg", "HA", 't "HA'), "Zg", {"code_enum": DMPHolidayEvent.HOLIDAY_A}),
    ("equipment", _msg("Ze", "RP", 't "RP'), "Ze", {"code_enum": DMPEquipmentEvent.REPAIR}),
    # A type code outside the category's table maps to no enum (AC is a qualifier, not a zone type).
    ("qualifier-fallback", _msg("Za", "AC", 't "AC'), "Za", {"code_enum": None}),
    (
        "real-time-status",
        _msg("Zc", "ON", 't "ON', 'v 002"OUT2'),
        "Zc",
        {"code_enum": DMPRealTimeStatusEvent.OUTPUT_ON, "device": "002", "device_name": "OUT2"},
    ),
    # Zs: "Number is in the type field" (\t 070); the type code carries no quote. 070 has no known text.
    (
        "system-message",
        _msg("Zs", "070", "t 070"),
        "Zs",
        {"system_code": "070", "system_text": None, "code_enum": None},
    ),
    ("unknown-category", _msg("Z?", None), None, {"code_enum": None}),
    (
        "door-access-Zj",
        _msg("Zj", "DA", 't "DA', 'v 001"FRONT DOOR', 'u 00005"ANNA'),
        "Zj",
        {"code_enum": DMPAccessEvent.ACCESS_GRANTED, "device": "001", "user": 5, "user_name": "ANNA"},
    ),
    ("lockdown-Zn", _msg("Zn", None), "Zn", {"code_enum": None}),
    (
        "force-arm-Zb",
        _msg("Zb", "BU", 't "BU', 'z 005"BACK DOOR', 'a 001"MAIN'),
        "Zb",
        {"code_enum": DMPZoneEvent.BURGLARY, "zone_number": 5, "area_number": 1},
    ),
    ("service-code-Zm", _msg("Zm", "ST", 't "ST'), "Zm", {"code_enum": DMPServiceUserEvent.START}),
    (
        "user-sub-message",
        _msg("Zq", "OP", 't "OP', 'u 00123"JOHN', 'a 002"GARAGE'),
        "Zq",
        {"code_enum": DMPArmingEvent.DISARMED, "user": 123, "user_name": "JOHN", "area": "002", "area_number": 2},
    ),
    # Numbers are at most 5 digits (u ddddd): a longer run is no number, and int() is never asked to read it
    # (CPython refuses over 4300 digits, which would break "never raises").
    (
        "over-long-number",
        _msg("Za", "BU", 't "BU', "z " + "1" * 4400, "u 123456"),
        "Za",
        {"zone_number": None, "user": None},
    ),
    # The reference names "e… qualifiers" but gives no layout after the e: `e "AC` (all areas armed, from
    # the LT-1959 constant) is an assumption **[bench]** until a Zq capture confirms it.
    (
        "qualifier-e",
        _msg("Zq", "CL", 't "CL', 'u 00001"ADMIN', 'a 001"MAIN', 'e "AC'),
        "Zq",
        {"code_enum": DMPArmingEvent.ARMED, "qualifiers": ("AC",)},
    ),
    # "Names are padded to 16 characters when a panel option is set".
    (
        "padded-16-names-and-numbers",
        _msg("Za", "BU", 't "BU', 'z 003"FRONT DOOR      ', 'a 001"MAIN            '),
        "Za",
        {"zone": "003", "zone_name": "FRONT DOOR", "zone_number": 3, "area_name": "MAIN", "area_number": 1},
    ),
    # "Inside names \ is sent as / and " as '": one-way, since a name may hold a real / or ' ("N/E DOOR"), so
    # names are kept as received.
    (
        "substituted-names-kept-as-received",
        _msg("Za", "BU", 't "BU', "z 003\"BOB/S 'DEN'", "a 001\"A/B 'C'"),
        "Za",
        {"zone_name": "BOB/S 'DEN'", "area_name": "A/B 'C'"},
    ),
]


@pytest.mark.parametrize(
    ("msg", "category", "expected"),
    [pytest.param(msg, category, expected, id=case_id) for case_id, msg, category, expected in PARSE_CASES],
)
def test_parse_s3_message(msg: S3Message, category: str | None, expected: dict[str, object]) -> None:
    evt = parse_s3_message(msg)
    assert evt.category == category
    assert evt.category is None or type(evt.category) is DMPEventType
    actual = {key: getattr(evt, key) for key in expected}
    assert actual == expected
    assert {key: type(value) for key, value in actual.items()} == {key: type(value) for key, value in expected.items()}
