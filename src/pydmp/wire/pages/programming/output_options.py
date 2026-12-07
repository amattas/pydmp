"""``?ZQ`` output options (docs/protocol.md "Programming pages ``?Z…``", ``?ZQ`` output options).

One fixed record, no name and no fill, whose length grows with the firmware level: :data:`OUTPUT_OPTIONS_LAYOUTS`
holds Remote Link's five templates verbatim.
"""

from collections.abc import Mapping
from typing import Final

from ....exceptions import DMPInvalidResponseError
from ....model.output_options import OutputAssignments, OutputOptions
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, decode_fixed_row, fixed_layout, template_fields
from ...replies import Data
from ..profiles import decode_areas_mask
from ._rows import convert, number, output

_PAGE: Final = "ZQ"
_UNWRITTEN: Final = "-"
_CUTOFF_DIGITS: Final = 2
_CUTOFF_OUTPUTS: Final = 6
_OFF: Final = 0
_BASE: Final = "ddeefffhhhiiirrrkkklllmmmnnnooopppqqqIIIJJJKKKLLLMMMNNNOOPP"
_TEMPLATES: Final = (
    (range(1, 114), _BASE),
    (range(114, 183), _BASE + "------SSSTTTUUU"),
    (range(183, 191), _BASE + "sssRRRSSSTTTUUUVVV"),
    (range(191, 192), _BASE + "sssRRRSSSTTTUUUVVVWWW"),
    (range(192, 600), _BASE + "sssRRRSSSTTTUUUVVVWWWXXX"),
)

_ROLES: Final[Mapping[str, str]] = {
    "comm_fail": "comm_fail",
    "fire": "fire_alarm",
    "fire_trbl": "fire_trouble",
    "ambush": "ambush",
    "ent_dly": "entry",
    "exit_dly": "exit",
    "ready": "ready",
    "phn_trbl": "phone_trouble",
    "late_close": "late_to_close",
    "dev_miss": "device_fail",
    "snsr_reset": "sensor_reset",
    "panic_out": "panic_alarm",
    "cls_wt_out": "closing_wait",
    "arm_almout": "arm_alarm",
    "su_alm_out": "supervisory_alarm",
    "end_exit": "end_exit",
    "disarm_out": "disarmed",
    "burglary": "burglary",
    "ac_fail": "ac_fail",
    "hm_per_out": "home_perimeter",
    "all_aw_out": "all_away",
    "sleep_out": "sleep",
    "co_out": "carbon_monoxide",
    "lockdn_out": "lockdown",
    "zonemn_out": "zone_monitor",
}
""":class:`OutputAssignments` attribute by field id."""

OUTPUT_OPTIONS_ITEMS: Final[Mapping[str, str]] = {
    "d": "cutoff_out",
    "e": "cutoff_tim",
    "f": "comm_fail",
    "h": "fire",
    "i": "fire_trbl",
    "r": "ambush",
    "k": "ent_dly",
    "l": "exit_dly",
    "m": "ready",
    "n": "phn_trbl",
    "o": "late_close",
    "p": "dev_miss",
    "q": "snsr_reset",
    "I": "panic_out",
    "J": "cls_wt_out",
    "K": "arm_almout",
    "L": "su_alm_out",
    "M": "end_exit",
    "N": "disarm_out",
    "O": "heat_saver",
    "P": "cool_saver",
    "s": "burglary",
    "R": "ac_fail",
    "S": "hm_per_out",
    "T": "all_aw_out",
    "U": "sleep_out",
    "V": "co_out",
    "W": "lockdn_out",
    "X": "zonemn_out",
}
"""Field id (Remote Link's, lower case) by layout letter."""

OUTPUT_OPTIONS_LAYOUTS: Final = LayoutTable(
    name="output_options",
    entries=tuple(
        (
            levels,
            fixed_layout(
                f"output_options_v{index}",
                *template_fields(template, OUTPUT_OPTIONS_ITEMS),
                named=False,
            ),
        )
        for index, (levels, template) in enumerate(_TEMPLATES, 1)
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?ZQ`` record layouts; the 6xx line, levels 600 and up, is refused."""


def _cutoff(text: str) -> tuple[int, ...]:
    outputs = decode_areas_mask(text, digits=_CUTOFF_DIGITS)
    if outputs and outputs[-1] > _CUTOFF_OUTPUTS:
        raise ValueError("cutoff output out of range")
    return outputs


def _temperature(text: str) -> int | None:
    return None if (value := number(text)) == _OFF else value


def decode_output_options(data: Data, *, level: FirmwareLevel) -> OutputOptions:
    """Decode the ``*ZQ`` reply.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout.

    Returns:
        The options; a role the level's layout does not carry, or that reads ``000`` or unwritten, is ``None``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not ``*ZQ``, is shorter than the layout, has text other than ``-``
            after it, or a field is malformed; the message names the layout or field only.
    """
    layout = OUTPUT_OPTIONS_LAYOUTS.select(level)
    if data.root != _PAGE or data.payload[layout.length :].strip(_UNWRITTEN):
        raise DMPInvalidResponseError(f"{layout.name}: not a *ZQ record")
    fields = decode_fixed_row(data.payload[: layout.length], layout)
    roles = {role: convert(fields, _PAGE, field, output) for field, role in _ROLES.items() if field in fields}
    return OutputOptions(
        cutoff_outputs=convert(fields, _PAGE, "cutoff_out", _cutoff),
        cutoff_minutes=convert(fields, _PAGE, "cutoff_tim", number),
        heat_saver_temperature=convert(fields, _PAGE, "heat_saver", _temperature),
        cool_saver_temperature=convert(fields, _PAGE, "cool_saver", _temperature),
        assignments=OutputAssignments(**roles),
    )
