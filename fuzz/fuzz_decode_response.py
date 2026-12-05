"""atheris target: FrameReader over raw panel reply bytes, then DMPProtocol.decode_response per frame.

Contract: ``FrameReader.feed`` and ``decode_response`` raise only ``DMPInvalidResponseError`` (frame
overflow, undecodable reply). Any other exception is a finding.
"""

import contextlib
import sys

from pydmp.exceptions import DMPInvalidResponseError
from pydmp.protocol import DMPProtocol
from pydmp.wire.framing import FrameReader

# An 8-character remote key, as the panel compares it (docs/protocol.md "Login !V2"), so user-code
# decryption runs the seeded path too.
_PROTOCOL = DMPProtocol("1", "ABCD1234")


def test_one_input(data: bytes) -> None:
    """Split ``data`` into frames and decode each one as the 1.x decoder receives it."""
    with contextlib.suppress(DMPInvalidResponseError):
        for frame in FrameReader().feed(data):
            _PROTOCOL.decode_response(b"\x02" + frame + b"\r")


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
