"""DMP status characters of area and zone status replies.

Includes:
- Convenience text mapping for common status characters seen in status replies
  (mirrors the mapping used by hass-dmp's StatusResponse).
"""

# Human-readable status strings live in const.strings (AREA_STATUS, ZONE_STATUS)

# Area status codes (from status replies A[AAA][state])
AREA_STATUS_ARMED_AWAY: str = "A"
AREA_STATUS_DISARMED: str = "D"
AREA_STATUS_ARMED_STAY: str = "S"

# Zone status codes (from status replies L[ZZZ][state])
ZONE_STATUS_NORMAL: str = "N"
ZONE_STATUS_OPEN: str = "O"
ZONE_STATUS_SHORT: str = "S"
ZONE_STATUS_BYPASSED: str = "X"
ZONE_STATUS_LOW_BATTERY: str = "L"
ZONE_STATUS_MISSING: str = "M"


# STATUS_TEXT is provided by const.strings to allow i18n later
