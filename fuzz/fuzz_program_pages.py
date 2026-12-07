"""atheris target: the programming page decoders (``*ZL``/``*Zl``, ``*Za``, ``*Zi``, ``*ZF``) over one reply body.

Input: byte 0 picks a firmware level from the layout boundaries (1-599), the rest is the reply body (latin-1,
as replies are), ``*`` + root + payload, dispatched on its root. Contract: the decoders raise only
``DMPInvalidResponseError`` (a page without its ``-`` fill or with rows and no row number; a malformed row is
counted, never raised) or ``DMPUnsupportedFirmwareError`` (``?Za`` below 100). Any other exception is a finding.
"""

import contextlib
import sys
from typing import Final

from pydmp.exceptions import DMPInvalidResponseError, DMPUnsupportedFirmwareError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.wire.pages.programming import decode_area_page, decode_device_page, decode_output_page, decode_zone_page
from pydmp.wire.replies import Data

_LEVELS: Final = tuple(
    FirmwareLevel(level)
    for level in (1, 99, 100, 108, 109, 171, 172, 180, 181, 182, 190, 191, 201, 202, 210, 211, 212, 213, 599)
)
_ROOT: Final = slice(1, 3)
_PAYLOAD: Final = 3


def test_one_input(data: bytes) -> None:
    """Decode ``data[1:]`` as the programming page its root names."""
    if len(data) < 1 + _PAYLOAD:
        return
    level, body = _LEVELS[data[0] % len(_LEVELS)], data[1:].decode("latin-1")
    root, payload = body[_ROOT], body[_PAYLOAD:]
    with contextlib.suppress(DMPInvalidResponseError, DMPUnsupportedFirmwareError):
        if root in {"ZL", "Zl"}:
            decode_zone_page(Data(root, payload), level=level)
        elif root == "Za":
            decode_area_page(Data(root, payload), level=level)
        elif root == "Zi":
            decode_output_page(Data(root, payload), level=level, repeat=data[0] or None)
        elif root == "ZF":
            decode_device_page(Data(root, payload), level=level)


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
