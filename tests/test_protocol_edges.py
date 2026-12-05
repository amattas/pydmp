import logging

import pytest
from pydmp.wire.pages._legacy import parse_outputs, parse_status, parse_user_profiles

from pydmp.const.protocol import RESPONSE_DELIMITER
from pydmp.protocol import DMPProtocol
from tests.pages import page_payload


def _frame(body: str) -> bytes:
    return f"{RESPONSE_DELIMITER}@    1{body}\r".encode()


@pytest.mark.parametrize(
    ("secret", "marker"),
    [
        pytest.param("1A2B3C4D5E6F", "*P=<redacted>", id="decode_response"),
    ],
)
def test_encode_command_redacts_remote_key(caplog: pytest.LogCaptureFixture, secret: str, marker: str) -> None:
    p = DMPProtocol("1", "S3CRETKY")
    with caplog.at_level(logging.DEBUG, logger="pydmp.protocol"):
        p.decode_response(_frame(f"*P=0001{secret}0A1B2C000000000000010125----YNN000000ALICE\x1e----"))
    # The user-code payload must never appear in the logs.
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert secret not in logged
    assert marker in logged


def test_decode_nak_detail() -> None:
    p = DMPProtocol("1", "")

    # NAK with detail -XU
    res = p.decode_response(_frame("-XU"))
    assert res == "NAK" and p.last_nak_detail == "XU"


def test_decode_unknown_states() -> None:
    # Area with unknown state
    sr = parse_status(page_payload("*WBA001ZAreaOne\x1e-", "WB"))
    assert sr.areas["001"].state == "unknown"

    # Zones unknown state
    sr2 = parse_status(page_payload("*WBL001ZFront\x1e-", "WB"))
    assert sr2.zones["001"].state == "unknown"


def test_empty_status_segments() -> None:
    # Empty WB
    sr = parse_status(page_payload("*WB-", "WB"))
    assert not sr.areas and not sr.zones


def test_output_status_decode() -> None:
    # Output status single item
    orsp = parse_outputs(page_payload("*WQ001SRelay1\x1e---", "WQ"))
    assert orsp.outputs["001"].mode == "S" and orsp.outputs["001"].name == "Relay1"


def test_user_profiles_short_record_name_fallback() -> None:
    # Short record (<49 chars) should use name from index 30+
    item = "001" + "C3000000" + "C3000000" + "001" + "MENUOPTS" + "SHORTNAME"
    resp = parse_user_profiles(page_payload("*U" + item + "\x1e----", "U"))
    assert resp.profiles and resp.profiles[0].name.endswith("SHORTNAME")
