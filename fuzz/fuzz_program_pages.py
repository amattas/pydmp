"""atheris target: the programming page decoders (``*Z…`` pages) over one reply body.

Pages: ``*ZL``/``*Zl``, ``*Za``, ``*Zi``, ``*ZF``, ``*ZG``, ``*ZK``, ``*ZH1``/``*ZH2`` and ``*ZQ``. Input: byte 0
picks a firmware level from the layout boundaries (1-599), the rest is the reply body (latin-1, as replies are),
``*`` + root + payload, dispatched on its root. Contract: the decoders raise only ``DMPInvalidResponseError`` (a
page without its ``-`` fill or with rows and no row number, a ``*ZH`` half that is not 20 cells, a ``*ZQ`` record
that is short or malformed; a malformed row is counted, never raised) or ``DMPUnsupportedFirmwareError``
(``?Za``/``?ZH`` below 100). Any other exception is a finding.
"""

import contextlib
import sys
from collections.abc import Callable, Mapping
from typing import Final

from pydmp.exceptions import DMPInvalidResponseError, DMPUnsupportedFirmwareError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.wire.pages.programming import (
    decode_area_page,
    decode_device_page,
    decode_holiday_half,
    decode_key_fob_page,
    decode_output_group_page,
    decode_output_options,
    decode_output_page,
    decode_zone_page,
)
from pydmp.wire.replies import Data

_BOUNDARIES: Final = (1, 99, 100, 108, 109, 171, 172, 180, 181, 182, 190, 191, 201, 202, 210, 211, 212, 213, 599)
_ZQ_BOUNDARIES: Final = (113, 114, 183, 192)
"""Appended after the older boundaries so earlier seeds keep their level."""
_LEVELS: Final = tuple(FirmwareLevel(level) for level in (*_BOUNDARIES, *_ZQ_BOUNDARIES))
_ROOT: Final = slice(1, 3)
_PAYLOAD: Final = 3
_DECODERS: Final[Mapping[str, Callable[..., object]]] = {
    "ZL": decode_zone_page,
    "Zl": decode_zone_page,
    "Za": decode_area_page,
    "ZF": decode_device_page,
    "ZG": decode_output_group_page,
    "ZK": decode_key_fob_page,
    "ZQ": decode_output_options,
}


def test_one_input(data: bytes) -> None:
    """Decode ``data[1:]`` as the programming page its root names."""
    if len(data) < 1 + _PAYLOAD:
        return
    level, body = _LEVELS[data[0] % len(_LEVELS)], data[1:].decode("latin-1")
    root, payload = body[_ROOT], body[_PAYLOAD:]
    with contextlib.suppress(DMPInvalidResponseError, DMPUnsupportedFirmwareError):
        if root == "Zi":
            decode_output_page(Data(root, payload), level=level, repeat=data[0] or None)
        elif root == "ZH":
            decode_holiday_half(Data(body[1 : _PAYLOAD + 1], body[_PAYLOAD + 1 :]), level=level)
        elif (decode := _DECODERS.get(root)) is not None:
            decode(Data(root, payload), level=level)


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
