"""atheris target: the ``?EI`` event-history page split and the history-row parse.

Input: the bytes are one ``+EI`` ``Data.payload`` (latin-1, as replies are). Contract: ``decode_history_page``
and ``parse_history_row`` raise only ``DMPInvalidResponseError`` (a bad index, a foreign root or a row that is
not ``acct5 /min5 Z…``; an unsplittable remainder is counted, never raised) and ``parse_s3_message`` never
raises. Any other exception is a finding.
"""

import contextlib
import sys

from pydmp.events.frame import message_from_body, parse_history_row
from pydmp.events.parser import parse_s3_message
from pydmp.exceptions import DMPInvalidResponseError
from pydmp.wire.pages.history import decode_history_page
from pydmp.wire.replies import Data


def test_one_input(data: bytes) -> None:
    """Split ``data`` as a ``+EI`` page and parse every row it yields."""
    with contextlib.suppress(DMPInvalidResponseError):
        page = decode_history_page(Data("EI", data.decode("latin-1")))
        for row in page.records:
            with contextlib.suppress(DMPInvalidResponseError):
                frame = parse_history_row(row)
                account = frame.account_field.decode("latin-1")
                parse_s3_message(message_from_body(account, frame.body, minutes_ago=frame.minutes_ago or 0))


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
