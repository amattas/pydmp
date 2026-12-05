"""Reply tokens and reply decoding against docs/protocol.md ("Framing", "Status tokens")."""

import re
from pathlib import Path
from typing import Final

from pydmp.wire.codes import NOT_MODELLED, SPECIAL_TOKENS, AckCode, AuthFailure, NakCode

PROTOCOL_MD: Final = Path(__file__).resolve().parents[1] / "docs" / "protocol.md"


def _reference_tokens() -> set[str]:
    """Every token on the "Status tokens" line and the "Built inline" line (a trailing ``…`` dropped)."""
    section = (
        PROTOCOL_MD.read_text(encoding="utf-8")
        .split("### Status tokens", 1)[1]
        .split("\n### ", 1)[0]
    )
    lines = section.splitlines()
    fixed = lines[
        lines.index(next(line for line in lines if line.startswith("66 fixed tokens")))
        + 1
    ]
    inline = next(line for line in lines if line.startswith("Built inline:"))
    return {token.rstrip("…") for token in re.findall(r"`([^`]+)`", fixed + inline)}


def test_token_catalogue_matches_reference() -> None:
    reference = _reference_tokens()
    categories = {
        "ack": {"+" + code for code in AckCode},
        "nak": {"-" + code for code in NakCode},
        "auth": {"-" + reason for reason in AuthFailure},
        "special": set(SPECIAL_TOKENS),
        "not modelled": set(NOT_MODELLED),
    }
    assert len(reference) == 66 + 7
    claimed = [token for tokens in categories.values() for token in tokens]
    assert sorted(claimed) == sorted(
        reference
    ), "each reference token in exactly one category, none invented"
    assert all(reason.strip() for reason in NOT_MODELLED.values())
    assert NakCode("XU").text == NakCode("YU").text == "Unused zone."
    assert NakCode("CS").text == NakCode("CL").text == "Unable to arm."
    assert {
        NakCode(c).text
        for c in ("C-V", "OV", "OP", "PV", "UV", "JV", "QV", "PA", "EV", "VV")
    } == {NakCode.PV.text}
    assert NakCode.PV.text not in {NakCode.CA.text, NakCode.D.text}
