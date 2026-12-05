from pydmp.wire.pages._legacy import parse_outputs, parse_user_profiles
from tests.pages import page_payload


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
