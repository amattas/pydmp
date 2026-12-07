"""``?ZK`` key-fob records (docs/protocol.md "Programming pages ``?Z…``", ``?ZK<NNN>`` key fobs).

One 78-character record on every firmware level, no name and no ``0x1E``: :data:`KEY_FOB_LAYOUTS`.
"""

from collections.abc import Mapping
from typing import Final

from ....model.programming import FobButton, KeyFob, KeyFobButton
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, fixed_layout, template_fields
from ...replies import Data
from ._rows import areas, bounded, convert, decode_record_page, number, output

_STOP: Final = 600
_PAGE: Final = "ZK"
_FILL: Final = "---"
_LAST: Final = 999
"""A fob's number is a zone number, 1-999 (Remote Link: 400-449 on XR150/XR550; **[bench]**, open item 7)."""
_NO_USER: Final = 32000
_NO_SERIAL: Final = "00000000"
_ACTIONS: Final = frozenset("OPSMFT")
_TEMPLATE: Final = "aaaUUUUUPPPPPPPPRcAAEEEEEEEEWIIIMDDHHHHHHHHZLLLQBBFFFFFFFFXJJJNCCGGGGGGGGYKKKO"

_BUTTONS: Final[tuple[tuple[FobButton, str, str], ...]] = (
    ("top", "1", "AEWIM"),
    ("bottom", "4", "DHZLQ"),
    ("left", "2", "BFXJN"),
    ("right", "3", "CGYKO"),
)
"""Each button in wire order: position, Remote Link button number, and its five layout letters."""

_BUTTON_FIELDS: Final = ("action_b", "areas_b", "press_tm", "output_b", "out_act_b")

KEY_FOB_ITEMS: Final[Mapping[str, str]] = {
    "a": "number",
    "U": "user_num",
    "P": "kf_serial",
    "R": "sup_time",
    "c": "buttons",
} | {
    letter: f"{field}{button}"
    for _, button, letters in _BUTTONS
    for letter, field in zip(letters, _BUTTON_FIELDS, strict=True)
}
"""Field id (Remote Link's, lower case) by layout letter."""

KEY_FOB_LAYOUTS: Final = LayoutTable(
    name="key_fobs",
    entries=(
        (
            range(1, _STOP),
            fixed_layout("key_fobs_v1", *template_fields(_TEMPLATE, KEY_FOB_ITEMS), named=False),
        ),
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?ZK`` record layout; the 6xx line, levels 600 and up, is refused."""


def _action(text: str) -> str:
    if text not in _ACTIONS:
        raise ValueError("not an output action")
    return text


def _digits(text: str) -> str:
    number(text)
    return text


def _button(fields: Mapping[str, str], position: FobButton, button: str) -> KeyFobButton:
    action, mask, press, selector, out_action = (f"{field}{button}" for field in _BUTTON_FIELDS)
    return KeyFobButton(
        position=position,
        action=convert(fields, _PAGE, action, _digits),
        areas=convert(fields, _PAGE, mask, areas),
        press_time=convert(fields, _PAGE, press, _digits),
        output=convert(fields, _PAGE, selector, output),
        output_action=convert(fields, _PAGE, out_action, _action),
    )


def _key_fob(fields: Mapping[str, str]) -> KeyFob:
    user = convert(fields, _PAGE, "user_num", number)
    serial = convert(fields, _PAGE, "kf_serial", _digits)
    return KeyFob(
        number=convert(fields, _PAGE, "number", bounded(_LAST)),
        user_number=None if user == _NO_USER else user,
        serial=None if serial == _NO_SERIAL else serial,
        supervision=convert(fields, _PAGE, "sup_time", _digits),
        button_count=convert(fields, _PAGE, "buttons", number),
        buttons=tuple(_button(fields, position, button) for position, button, _ in _BUTTONS),
    )


def decode_key_fob_page(data: Data, *, level: FirmwareLevel) -> NumberedPage[KeyFob]:
    """Decode one ``*ZK`` reply: up to two 78-character records from the requested number, then ``---``.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout.

    Returns:
        The page (no record when the body is only ``-``); a malformed record (short, non-digit or out-of-range number,
        bad area mask, output selector or output action) is counted in ``skipped`` and its number still sets
        ``last_number``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``*ZK`` page ending in its ``---`` fill.
    """
    return decode_record_page(data, _PAGE, level=level, layouts=KEY_FOB_LAYOUTS, build=_key_fob, fill=_FILL)
