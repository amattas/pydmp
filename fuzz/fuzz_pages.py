"""atheris target: the scan-page and system-page decoders over one ``Data.payload``.

Contract: ``decode_wb_page``, ``decode_wa_page`` and ``decode_wq_page`` raise only ``DMPInvalidResponseError`` (a
page without its tail; a malformed record is counted, never raised); the system decoders (``* ``, ``*ZX1``,
``*WS``, ``*WX``, ``+EM``) raise only ``DMPInvalidResponseError`` or return a value. Any other exception is a finding.
"""

import contextlib
import sys

from pydmp.exceptions import DMPInvalidResponseError
from pydmp.wire.pages.scans import decode_wa_page, decode_wb_page, decode_wq_page
from pydmp.wire.pages.system import (
    build_identity,
    decode_em_header,
    decode_inventory,
    decode_system_status,
)
from pydmp.wire.replies import Data


def test_one_input(data: bytes) -> None:
    """Decode ``data`` (latin-1, as replies are) with every page decoder."""
    payload = data.decode("latin-1")
    for decode in (decode_wb_page, decode_wa_page, decode_wq_page):
        with contextlib.suppress(DMPInvalidResponseError):
            decode(payload)
    with contextlib.suppress(DMPInvalidResponseError):
        decode_system_status(Data("WS", payload))
    with contextlib.suppress(DMPInvalidResponseError):
        decode_inventory(Data("WX", payload))
    with contextlib.suppress(DMPInvalidResponseError):
        decode_em_header(Data("EM", payload))
    for version, zx1 in (
        (payload, "000B9402C5A900035FE1"),
        ("213 X15012/17/21213 ", payload),
    ):
        with contextlib.suppress(DMPInvalidResponseError):
            build_identity(Data(" ", version), Data("ZX1", zx1))


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
