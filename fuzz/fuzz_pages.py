"""atheris target: the ``*WB``, ``*WA`` and ``*WQ`` scan-page decoders over one ``Data.payload``.

Contract: ``decode_wb_page``, ``decode_wa_page`` and ``decode_wq_page`` raise only
``DMPInvalidResponseError`` (a page without its tail); a malformed record is counted, never raised.
Any other exception is a finding.
"""

import contextlib
import sys

from pydmp.exceptions import DMPInvalidResponseError
from pydmp.wire.pages.scans import decode_wa_page, decode_wb_page, decode_wq_page


def test_one_input(data: bytes) -> None:
    """Decode ``data`` (latin-1, as replies are) with every page decoder."""
    payload = data.decode("latin-1")
    for decode in (decode_wb_page, decode_wa_page, decode_wq_page):
        with contextlib.suppress(DMPInvalidResponseError):
            decode(payload)


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
