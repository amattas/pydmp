"""atheris target: Serial 3 frames as the panel pushes them, through the listener's public entry points.

Splits the stream on CR as ``DMPStatusServer`` does, checks each line with ``parse_frame`` and, for a frame
with a valid CRC, builds the message with ``message_from_body`` and parses it with ``parse_s3_message``.

Contract: ``parse_frame`` raises only ``DMPInvalidResponseError`` (a line that is not a frame, which the
listener ignores without a reply); ``message_from_body`` and ``parse_s3_message`` never raise. Any other
exception is a finding.
"""

import sys

from pydmp.events.frame import message_from_body, parse_frame
from pydmp.events.parser import parse_s3_message
from pydmp.exceptions import DMPInvalidResponseError


def test_one_input(data: bytes) -> None:
    """Split ``data`` on CR and run every line through the listener's frame and parse path."""
    for line in data.split(b"\r"):
        try:
            frame = parse_frame(line)
        except DMPInvalidResponseError:
            continue
        if frame.crc_valid:
            account = frame.account_field.decode("ascii")
            parse_s3_message(message_from_body(account, frame.body, minutes_ago=frame.minutes_ago or 0))


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
