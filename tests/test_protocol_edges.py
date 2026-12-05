from pydmp.wire.pages._legacy import parse_outputs, parse_status, parse_user_profiles
from tests.pages import page_payload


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
    assert not sr.areas
    assert not sr.zones


def test_output_status_decode() -> None:
    # Output status single item
    orsp = parse_outputs(page_payload("*WQ001SRelay1\x1e---", "WQ"))
    assert orsp.outputs["001"].mode == "S"
    assert orsp.outputs["001"].name == "Relay1"


def test_user_profiles_short_record_name_fallback() -> None:
    # Short record (<49 chars) should use name from index 30+
    item = "001" + "C3000000" + "C3000000" + "001" + "MENUOPTS" + "SHORTNAME"
    resp = parse_user_profiles(page_payload("*U" + item + "\x1e----", "U"))
    assert resp.profiles
    assert resp.profiles[0].name.endswith("SHORTNAME")
