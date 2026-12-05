import logging

import pytest

from pydmp.const.commands import DMPCommand
from pydmp.const.protocol import RESPONSE_DELIMITER
from pydmp.protocol import DMPProtocol, OutputsResponse, StatusResponse


def _frame(body: str) -> bytes:
    return f"{RESPONSE_DELIMITER}@    1{body}\r".encode()


@pytest.mark.parametrize(
    ("call_site", "secret", "marker"),
    [
        pytest.param("encode_command", "S3CRETKEY", "!V2<redacted>", id="encode_command"),
        pytest.param("decode_response", "1A2B3C4D5E6F", "*P=<redacted>", id="decode_response"),
    ],
)
def test_encode_command_redacts_remote_key(
    caplog: pytest.LogCaptureFixture, call_site: str, secret: str, marker: str
) -> None:
    p = DMPProtocol("1", "S3CRETKEY")
    with caplog.at_level(logging.DEBUG, logger="pydmp.protocol"):
        if call_site == "encode_command":
            frame = p.encode_command(DMPCommand.AUTH.value, key="S3CRETKEY")
            # The wire frame itself must still carry the real key.
            assert b"!V2S3CRETKEY" in frame
        else:
            p.decode_response(_frame(f"*P=0001{secret}0A1B2C000000000000010125----YNN000000ALICE\x1e----"))
    # But it must never appear in the logs.
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert secret not in logged
    assert marker in logged


def test_decode_nak_detail() -> None:
    p = DMPProtocol("1", "")

    # NAK with detail -XU
    res = p.decode_response(_frame("-XU"))
    assert res == "NAK" and p.last_nak_detail == "XU"


def test_decode_unknown_states() -> None:
    p = DMPProtocol("1", "")

    # Area with unknown state
    sr = p.decode_response(_frame("+!WBA  1ZAreaOne\x1e-"))
    assert isinstance(sr, StatusResponse)
    assert sr.areas["1"].state == "unknown"

    # Zones unknown state
    sr2 = p.decode_response(_frame("+!WBL001ZFront\x1e-"))
    assert isinstance(sr2, StatusResponse)
    assert sr2.zones["001"].state == "unknown"


def test_empty_status_segments() -> None:
    p = DMPProtocol("1", "")
    # Empty WB
    sr = p.decode_response(_frame("+!WB-"))
    assert isinstance(sr, StatusResponse)
    assert not sr.areas and not sr.zones


def test_output_status_decode() -> None:
    p = DMPProtocol("1", "")
    # Output status single item
    orsp = p.decode_response(_frame("+*WQ001SRelay1\x1e-"))
    assert isinstance(orsp, OutputsResponse)
    assert orsp.outputs["001"].mode == "S" and orsp.outputs["001"].name == "Relay1"


def test_user_profiles_short_record_name_fallback() -> None:
    p = DMPProtocol("1", "")
    # Short record (<49 chars) should use name from index 30+
    item = "001" + "C3000000" + "C3000000" + "001" + "MENUOPTS" + "SHORTNAME"
    resp = p.decode_response(_frame("+*U" + item + "\x1e-"))
    from pydmp.protocol import UserProfilesResponse

    assert isinstance(resp, UserProfilesResponse)
    assert resp.profiles and resp.profiles[0].name.endswith("SHORTNAME")
