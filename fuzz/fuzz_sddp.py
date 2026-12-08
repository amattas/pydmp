"""atheris target: the SDDP datagram parser, the panel mapping and the panel table over one untrusted datagram.

Contract: ``parse_sddp``, ``panel_from_message`` and ``PanelTable.observe`` raise nothing; a malformed or foreign
datagram maps to ``None``. The sender is taken from the datagram's own ``From`` (else ``192.0.2.9``) so that a
well-formed announcement reaches the table.
"""

import sys

from pydmp.discovery.sddp import PanelTable, panel_from_message, parse_sddp


def test_one_input(data: bytes) -> None:
    """Parse ``data``, map it to a panel and record that panel in a fresh table."""
    msg = parse_sddp(data)
    if msg is None:
        return
    source = msg.headers.get("from", "").rpartition(":")[0] or "192.0.2.9"
    panel = panel_from_message(msg, source=source, seen_at=0.0)
    if panel is not None:
        PanelTable().observe(panel)


def main() -> None:
    """Run the target under atheris."""
    import atheris

    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
