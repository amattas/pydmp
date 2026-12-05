"""atheris target: FrameReader over raw panel reply bytes, then decode_reply per frame.

Contract: ``FrameReader.feed`` and ``decode_reply`` raise only ``DMPInvalidResponseError`` (frame
overflow, undecodable reply). Any other exception is a finding.
"""

import contextlib
import sys

from pydmp.exceptions import DMPInvalidResponseError
from pydmp.wire.framing import FrameReader
from pydmp.wire.replies import decode_reply


def test_one_input(data: bytes) -> None:
    """Split ``data`` into frames and decode each one."""
    with contextlib.suppress(DMPInvalidResponseError):
        for frame in FrameReader().feed(data):
            decode_reply(frame)


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
