"""Reply tokens and reply decoding against docs/protocol.md ("Framing", "Status tokens")."""

import re
from pathlib import Path
from typing import Final

import pytest

from pydmp.exceptions import DMPInvalidResponseError
from pydmp.model.results import FaultedZone
from pydmp.testing.frames import RECORD_END, reply
from pydmp.wire.codes import NOT_MODELLED, SPECIAL_TOKENS, AckCode, AuthFailure, NakCode
from pydmp.wire.framing import FrameReader
from pydmp.wire.replies import (
    Ack,
    Data,
    KeepAlive,
    LoginAccepted,
    LoginRefused,
    Nak,
    Rejected,
    Reply,
    SessionClosed,
    decode_reply,
)

PROTOCOL_MD: Final = Path(__file__).resolve().parents[1] / "docs" / "protocol.md"


def _reference_tokens() -> set[str]:
    """Every token on the "Status tokens" line and the "Built inline" line (a trailing ``…`` dropped)."""
    section = PROTOCOL_MD.read_text(encoding="utf-8").split("### Status tokens", 1)[1].split("\n### ", 1)[0]
    lines = section.splitlines()
    fixed = lines[lines.index(next(line for line in lines if line.startswith("66 fixed tokens"))) + 1]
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
    assert sorted(claimed) == sorted(reference), "each reference token in exactly one category, none invented"
    assert all(reason.strip() for reason in NOT_MODELLED.values())
    assert NakCode("XU").text == NakCode("YU").text == "Unused zone."
    assert NakCode("CS").text == NakCode("CL").text == "Unable to arm."
    assert {NakCode(c).text for c in ("C-V", "OV", "OP", "PV", "UV", "JV", "QV", "PA", "EV", "VV")} == {NakCode.PV.text}
    assert NakCode.PV.text not in {NakCode.CA.text, NakCode.D.text}


def _faulted(count: int) -> str:
    return "".join(f"{n:03d}{f'ZONE {n}':<16}" for n in range(1, count + 1))


_WB = f"*WBA001DPERIMETER{RECORD_END}L001NFRONT DOOR{RECORD_END}-"


@pytest.mark.parametrize(
    ("wire", "expected"),
    [
        # Framing > Reply literal: account 1 is "@" + SP + 4 spaces + "1".
        pytest.param(b"\x02@     1+C\r\x00", Ack(AckCode.C), id="+C-literal"),
        pytest.param(reply("1", "+CB"), Ack(AckCode.CB), id="+CB"),
        pytest.param(reply("1", "+CF"), Ack(AckCode.CF), id="+CF"),
        pytest.param(reply("1", "+E"), Ack(AckCode.E), id="+E"),
        pytest.param(reply("1", "-CA"), Nak(NakCode.CA), id="-CA"),
        pytest.param(
            reply("1", "-CS" + _faulted(1)), Nak(NakCode.CS, (FaultedZone(zone=1, name="ZONE 1"),)), id="-CS+1"
        ),
        pytest.param(
            reply("1", "-CS" + _faulted(5)),
            Nak(NakCode.CS, tuple(FaultedZone(zone=n, name=f"ZONE {n}") for n in range(1, 6))),
            id="-CS+5",
        ),
        pytest.param(
            reply("1", "-CS" + _faulted(1) + "002BACK"),
            Nak(NakCode.CS, (FaultedZone(zone=1, name="ZONE 1"),)),
            id="-CS+partial",
        ),
        pytest.param(reply("1", "-CL"), Nak(NakCode.CL), id="-CL-bare"),
        pytest.param(reply("1", "-XU"), Nak(NakCode.XU), id="-XU"),
        pytest.param(reply("1", "-C-V"), Nak(NakCode.C_V), id="-C-V"),
        pytest.param(reply("1", "--"), Rejected(), id="--"),
        pytest.param(reply("1", "*H"), KeepAlive(), id="*H"),
        pytest.param(reply("1", "+V"), SessionClosed(), id="+V"),
        pytest.param(
            reply("1", "+V0200001" + "00001" + "00002"),
            LoginAccepted(flag=0, account="00001", area_accounts=("00001", "00002")),
            id="+V0-2-areas",
        ),
        pytest.param(reply("1", "-VC"), LoginRefused(AuthFailure.WRONG_KEY), id="-VC"),
        pytest.param(reply("1", "-VA"), LoginRefused(AuthFailure.NOT_ALLOWED), id="-VA"),
        pytest.param(reply("1", "-VB"), LoginRefused(AuthFailure.BUSY), id="-VB"),
        # Framing > Reply literal: account 12345; the header account is never compared with the session's.
        pytest.param(b"\x02@ 12345-VU\r\x00", LoginRefused(AuthFailure.ACCOUNT_MISMATCH), id="-VU-literal"),
        pytest.param(reply("1", _WB), Data("WB", _WB[3:]), id="*WB"),
        pytest.param(reply("1", "* 213 X15012/17/21213 "), Data(" ", "213 X15012/17/21213 "), id="version"),
        pytest.param(reply("1", "*P=0A1B2C" + RECORD_END + "----"), Data("P=", "0A1B2C\x1e----"), id="*P="),
        # Status tokens: +EM… is built inline; it is the Get time / event history ?EM header, not Ack(+E).
        pytest.param(reply("1", "+EM00000143005120426605"), Data("EM", "00000143005120426605"), id="+EM-get-time"),
        # Status tokens: +EI… is built inline too (Get time / event history ?EI): the last row's index, then rows.
        pytest.param(
            reply("1", '+EI00001    1 /00012Za\\010\\t "BU\\'),
            Data("EI", '00001    1 /00012Za\\010\\t "BU\\'),
            id="+EI-page",
        ),
        pytest.param(reply("1", "+EI-----"), Data("EI", "-----"), id="+EI-no-rows"),
        pytest.param(reply("1", "+ZZ"), "ZZ", id="raises-unknown-ack"),
        pytest.param(reply("1", "*ZZSECRET"), "SECRET", id="raises-unknown-data"),
        pytest.param(reply("1", ""), None, id="raises-empty-body"),
        # W2: a 4-space header ("@    1") is not "@" + SP + 5 characters.
        pytest.param(b"\x02@    1+C\r", "+C", id="raises-bad-header"),
    ],
)
def test_decode_reply(wire: bytes, expected: Reply | str | None) -> None:
    (frame,) = FrameReader().feed(wire)
    if isinstance(expected, str | None):
        with pytest.raises(DMPInvalidResponseError) as caught:
            decode_reply(frame)
        assert expected is None or expected not in str(caught.value)
        assert caught.value.__cause__ is None
        return
    decoded = decode_reply(frame)
    assert decoded == expected
    assert type(decoded) is type(expected)
    if isinstance(decoded, Data):
        assert decoded.payload not in repr(decoded)
