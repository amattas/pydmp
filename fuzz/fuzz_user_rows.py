"""atheris target: the ``?P=`` and ``?U`` page decoders over one ``Data.payload``.

Input: byte 0 picks the firmware level (171, 190 or 213), byte 1 is the key term, the rest is the payload
(latin-1, as replies are). Contract: ``decode_user_page`` and ``decode_profile_page`` raise only
``DMPInvalidResponseError`` (a page without its ``----`` fill, a foreign root or a pager with no row number;
a malformed row is counted, never raised) or ``DMPUnsupportedFirmwareError``. Any other exception is a finding.
"""

import contextlib
import sys
from typing import Final

from pydmp.exceptions import DMPInvalidResponseError, DMPUnsupportedFirmwareError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.wire.pages.profiles import decode_profile_page
from pydmp.wire.pages.users import decode_user_page
from pydmp.wire.replies import Data

_LEVELS: Final = (FirmwareLevel(171), FirmwareLevel(190), FirmwareLevel(213))
_HEADER: Final = 2


def test_one_input(data: bytes) -> None:
    """Decode ``data`` as a ``*P=`` page and as a ``*U`` page."""
    if len(data) < _HEADER:
        return
    level, key_term, payload = (
        _LEVELS[data[0] % len(_LEVELS)],
        data[1],
        data[_HEADER:].decode("latin-1"),
    )
    with contextlib.suppress(DMPInvalidResponseError, DMPUnsupportedFirmwareError):
        decode_user_page(Data("P=", payload), level=level, account=1, key_term=key_term)
    with contextlib.suppress(DMPInvalidResponseError, DMPUnsupportedFirmwareError):
        decode_profile_page(Data("U", payload), level=level)


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
