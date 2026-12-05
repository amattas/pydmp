"""Human‑readable strings for statuses and system messages.

This module centralizes user‑facing strings to make future
internationalization (i18n) straightforward. By default, it
exposes English strings. A future enhancement could expose
per‑locale mappings and a simple selection mechanism.
"""

from ..model.state import AreaState, OutputState, ZoneState

# Status text, split by entity to avoid ambiguity (e.g., 'S'); keyed by the state enums, which are the
# wire letters, so a letter looks up the same text.

# Areas: the panel reports armed or disarmed only (docs/protocol.md "Areas ?WA<aa>").
AREA_STATUS: dict[AreaState, str] = {
    AreaState.ARMED: "Armed",
    AreaState.DISARMED: "Disarmed",
}

# Zones: N/O/S/X/L/M and - (docs/protocol.md "Zones ?WB").
ZONE_STATUS: dict[ZoneState, str] = {
    ZoneState.NORMAL: "Normal",
    ZoneState.OPEN: "Open",
    ZoneState.SHORT: "Short",
    ZoneState.BYPASSED: "Bypassed",
    ZoneState.LOW_BATTERY: "Low Battery",
    ZoneState.MISSING: "Missing",
    ZoneState.UNUSED: "Unused",
}


# Outputs: the ?WQ letters O/S/P/T/W/a/t, and M, a command mode only (docs/protocol.md "Outputs ?WQ<sss>").
OUTPUT_STATUS: dict[OutputState, str] = {
    OutputState.OFF: "Off",
    OutputState.STEADY: "Steady",
    OutputState.PULSE: "Pulse",
    OutputState.TEMPORAL: "Temporal",
    OutputState.WINK: "Wink",
    OutputState.PANIC_ALARM: "Panic Alarm",
    OutputState.PANIC_TEST: "Panic Test",
    OutputState.MOMENTARY: "Momentary",
}


# System message codes (subset per LT-1959)
SYSTEM_MESSAGES: dict[str, str] = {
    "000": "AC Power Restored",
    "001": "Standby Battery Restored",
    "002": "Communications Line Restored",
    "003": "Panel Tamper Restored",
    "004": "Backup Communications Restored",
    "005": "Panel Ground Restored",
    "006": "System Not Armed by Scheduled Time",
    "007": "Automatic Communication Test",
    "008": "AC Power Failure",
    "009": "Low Standby Battery",
    "010": "Low Communications Signal",
    "011": "Panel Tamper",
    "012": "Backup Communications Failure",
    "013": "Panel Ground Fault",
    "014": "Non-Alarm Message Overflow",
    "015": "Ambush/Silent Alarm",
    "018": "Alarm Message Overflow",
    "023": "Local Panel Test",
    "026": "Auxiliary Fuse Trouble",
    "027": "Auxiliary Fuse Restored",
    "028": "Telephone Line 1 Fault",
    "029": "Telephone Line 1 Restore",
    "030": "Telephone Line 2 Fault",
    "031": "Telephone Line 2 Restore",
    "032": "Supervised Wireless Interference",
    "033": "Early Morning Ambush",
    "034": "Alarm Silenced",
    "035": "Alarm Bell Normal",
    "038": "Bell Circuit Trouble",
    "039": "Bell Circuit Restored",
    "040": "Fire Alarm Message Overflow",
    "041": "Panic Zone Alarm Overflow",
    "042": "Burglary Zone Alarm Overflow",
    "043": "Bell Fuse Trouble",
    "044": "Fire/Burglary Trouble Overflow",
    "045": "Abort Signal Received",
    "046": "Zone Swinger Automatically Bypassed",
    "047": "Zone Swinger Automatically Reset",
    "048": "Backup Battery Critical - Last Message Before Poweroff",
    "049": "Cancel Signal Received",
    "050": "Supervised Wireless Trouble",
    "051": "Remote Programming",
    "053": "Bell Fuse Restored",
    "054": "Unsuccessful Remote Connect",
    "071": "Time Request",
    "072": "Network Trouble",
    "073": "Network Restoral",
    "074": "Panel Tamper During Armed State",
    "077": "Unauthorized Entry",
    "078": "System Recently Armed",
    "079": "Signal During Opened Period",
    "080": "Exit Error",
    "083": "Remote Programming Complete",
    "084": "Remote Command Received",
    "086": "Local Programming",
    "087": "Transmit Failed - Messages Not Sent",
    "088": "Automatic Test - Troubled System",
    "089": "Supervised Wireless Restored",
    "091": "Services Requested",
    "092": "No Arm/Disarm Activity",
    "093": "User Activity Not Detected",
    "094": "Activity Check Enabled",
    "095": "Activity Check Disabled",
    "096": "Alarm Verified",
    "097": "Network Test OK",
    "101": "Device Missing",
    "102": "Device Restored",
    "121": "Excessive Cellular Communication",
    "122": "Cell Communication Suppressed: Excessive Data",
}
