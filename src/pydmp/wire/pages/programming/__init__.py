"""Programming page rows (``?ZL``/``?Zl``, ``?Za``, ``?Zi``, ``?ZF``, ``?ZG``) by firmware level.

docs/protocol.md "Programming pages ``?Z…``". Pure: the decoders never log, and a malformed row is counted
in the page's ``skipped``, not raised.
"""

from .areas import AREA_LAYOUTS, decode_area_page
from .devices import DEVICE_LAYOUTS, decode_device_page
from .groups import OUTPUT_GROUP_LAYOUTS, decode_output_group_page
from .outputs import OUTPUT_LAYOUTS, decode_output_page
from .zones import ZONE_LAYOUTS, decode_zone_page

__all__ = [
    "AREA_LAYOUTS",
    "DEVICE_LAYOUTS",
    "OUTPUT_GROUP_LAYOUTS",
    "OUTPUT_LAYOUTS",
    "ZONE_LAYOUTS",
    "decode_area_page",
    "decode_device_page",
    "decode_output_group_page",
    "decode_output_page",
    "decode_zone_page",
]
