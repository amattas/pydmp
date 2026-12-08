"""atheris target: the MQTT command payload parser over one untrusted message payload.

Input: the whole input is the payload, parsed as every command. Contract: ``parse_command`` raises only
``DMPInvalidParameterError`` (its ``CommandPayloadError``: too large, not UTF-8 JSON, not an object, a duplicate,
unknown, missing or mistyped key). Any other exception (a ``RecursionError`` from deep nesting, a bare
``ValueError`` from a conversion) is a finding. Needs the ``[mqtt]`` extra (``pydmp.mqtt`` imports aiomqtt).
"""

import contextlib
import sys

from pydmp.exceptions import DMPInvalidParameterError
from pydmp.mqtt.commands import CommandName, parse_command


def test_one_input(data: bytes) -> None:
    """Parse ``data`` as the payload of each command."""
    for name in CommandName:
        with contextlib.suppress(DMPInvalidParameterError):
            parse_command(name, data)


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
