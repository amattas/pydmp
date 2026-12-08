"""DMP Serial 3 event categories and type codes (docs/protocol.md "Realtime events (Serial 3 / PC Log)").

Derived from DMP LT-1959 "SCS-VR Reference Guide: Panel Messages". This file defines:

- Event categories (the ``Z<e>`` event definition)
- Event type codes (the ``t "XX`` type field), grouped by category

Some codes (e.g. ``AD``, ``IN``, ``PR``) are reused across categories, so each category has its own enum;
the legacy :class:`DMPEvent` keeps common codes but is not exhaustive. ``parse_s3_message`` sets
``code_enum`` from the category's enum.
"""

from enum import StrEnum


class DMPEventType(StrEnum):
    """Event definition categories (``Z<e>``)."""

    ZONE_ALARM = "Za"
    ZONE_FORCE_ARM = "Zb"
    REAL_TIME_STATUS = "Zc"  # Entré/real-time status
    WIRELESS_LOW_BATTERY = "Zd"
    EQUIPMENT = "Ze"
    ZONE_FAIL = "Zf"
    HOLIDAYS = "Zg"
    WIRELESS_ZONE_MISSING = "Zh"
    ZONE_TAMPER = "Zi"
    DOOR_ACCESS = "Zj"
    WALK_TEST_VERIFY = "Zk"
    SCHEDULES = "Zl"
    SERVICE_CODE = "Zm"
    LOCKDOWN = "Zn"
    ZONE_TRIP_COUNT = "Zp"
    ARMING_STATUS = "Zq"
    ZONE_RESTORE = "Zr"
    SYSTEM_MESSAGE = "Zs"
    ZONE_TROUBLE = "Zt"
    USER_CODES = "Zu"
    ZONE_FAULT = "Zw"
    ZONE_BYPASS = "Zx"
    ZONE_RESET = "Zy"
    RESERVED = "Zz"


class DMPEvent(StrEnum):
    """Common event type codes (legacy, unscoped).

    Prefer the category-specific enums below for full coverage and to avoid
    ambiguity where the same code is reused across categories.
    """

    BLANK = "BL"
    FIRE = "FI"
    BURGLARY = "BU"
    SUPERVISORY = "SV"
    PANIC = "PN"
    EMERGENCY = "EM"
    AUXILIARY_1 = "A1"
    AUXILIARY_2 = "A2"
    CARBON_MONOXIDE = "CO"
    VIDEO_ALARM = "VA"

    DOOR_ACCESS_GRANTED = "DA"
    DOOR_ACCESS_DENIED_ARMED = "AA"
    DOOR_ACCESS_DENIED_INVALID_AREA = "IA"
    DOOR_ACCESS_DENIED_INVALID_TIME = "IT"
    DOOR_ACCESS_DENIED_PREVIOUS = "AP"
    DOOR_ACCESS_DENIED_INVALID_CODE = "IC"
    DOOR_ACCESS_DENIED_INVALID_LEVEL = "IL"
    DOOR_ACCESS_DENIED_WRONG_PIN = "WP"

    DOOR_OPEN = "DO"
    DOOR_CLOSED = "DC"
    DOOR_HELD_OPEN = "HO"
    DOOR_FORCED_OPEN = "FO"
    OUTPUT_ON = "ON"
    OUTPUT_OFF = "OF"
    OUTPUT_PULSE = "PL"
    OUTPUT_TEMPORAL = "TP"
    OUTPUT_MOMENTARY = "MO"

    EQUIPMENT_REPAIR = "RP"
    EQUIPMENT_REPLACE = "RL"
    EQUIPMENT_REMOVE = "RM"
    EQUIPMENT_ADJUST = "AJ"
    EQUIPMENT_TEST = "TS"

    AREA_DISARMED = "OP"
    AREA_ARMED = "CL"
    AREA_LATE_TO_ARM = "LA"

    USER_CODE_CHANGED = "CH"
    USER_CODE_DELETED = "DE"
    USER_CODE_ADDED = "AD"

    SERVICE_START = "ST"
    SERVICE_STOP = "SP"
    SERVICE = "DT"
    ALL_AREAS_ARMED = "AC"
    LOCAL_ALARM_OR_RESTORE = "LC"


class DMPZoneEvent(StrEnum):
    """Zone type of a zone event (``Za Zr Zt Zw Zx Zy Zb``): ``BL FI BU SV PN EM A1 A2 CO``."""

    BLANK = "BL"
    FIRE = "FI"
    BURGLARY = "BU"
    SUPERVISORY = "SV"
    PANIC = "PN"
    EMERGENCY = "EM"
    AUXILIARY_1 = "A1"
    AUXILIARY_2 = "A2"
    CARBON_MONOXIDE = "CO"
    VIDEO_ALARM = "VA"


class DMPScheduleEvent(StrEnum):
    """Schedule change type (``Zl``)."""

    PERMANENT = "PE"
    TEMPORARY = "TE"
    PRIMARY = "PR"
    SECONDARY = "SE"
    SHIFT_ONE = "S1"
    SHIFT_TWO = "S2"
    SHIFT_THREE = "S3"
    SHIFT_FOUR = "S4"


class DMPHolidayEvent(StrEnum):
    """Holiday change type (``Zg``)."""

    HOLIDAY_A = "HA"
    HOLIDAY_B = "HB"
    HOLIDAY_C = "HC"


class DMPUserCodeEvent(StrEnum):
    """User code change type (``Zu``)."""

    ADDED = "AD"
    CHANGED = "CH"
    DELETED = "DE"
    INACTIVE = "IN"


class DMPArmingEvent(StrEnum):
    """Arming status (``Zq``): ``OP`` disarmed, ``CL`` armed, ``LA`` late to arm."""

    DISARMED = "OP"
    ARMED = "CL"
    LATE_TO_ARM = "LA"


class DMPAccessEvent(StrEnum):
    """Door access result (``Zj``): ``DA`` granted, the rest denied."""

    ACCESS_GRANTED = "DA"
    DENIED_ARMED = "AA"
    DENIED_INVALID_AREA = "IA"
    DENIED_INVALID_TIME = "IT"
    DENIED_PREVIOUS = "AP"
    DENIED_INVALID_CODE = "IC"
    DENIED_INVALID_LEVEL = "IL"
    DENIED_WRONG_PIN = "WP"
    DENIED_INACTIVE_USER = "IN"


class DMPRealTimeStatusEvent(StrEnum):
    """Realtime status (``Zc``): zone or door ``DO DC HO FO``, output ``ON OF PL TP MO``."""

    DOOR_OPEN = "DO"
    DOOR_CLOSED = "DC"
    DOOR_HELD_OPEN = "HO"
    DOOR_FORCED_OPEN = "FO"
    OUTPUT_ON = "ON"
    OUTPUT_OFF = "OF"
    OUTPUT_PULSE = "PL"
    OUTPUT_TEMPORAL = "TP"
    OUTPUT_MOMENTARY = "MO"


class DMPEquipmentEvent(StrEnum):
    """Equipment event type (``Ze``)."""

    REPAIR = "RP"
    REPLACE = "RL"
    ADD = "AD"
    REMOVE = "RM"
    ADJUST = "AJ"
    TEST = "TS"
    SYSTEM_OPTIONS_EEPROM = "SO"
    PRINTER_EEPROM = "PR"
    LINE_CARD_EEPROM = "LC"
    HOST_PORT_1_EEPROM = "H1"
    HOST_PORT_2_EEPROM = "H2"
    SERIAL_PORT_EEPROM = "SP"
    LOG = "LG"
    ENTIRE_EEPROM = "EE"
    CONTACT_ID = "CD"


class DMPServiceUserEvent(StrEnum):
    """Service user start or stop (``Zm``)."""

    START = "ST"
    STOP = "SP"


class DMPQualifierEvent(StrEnum):
    """Qualifier codes (``e "XX``); also the ``code_enum`` fallback for categories without type codes."""

    SERVICE = "DT"
    ALL_AREAS_ARMED = "AC"
    LOCAL_ALARM_OR_RESTORE = "LC"
