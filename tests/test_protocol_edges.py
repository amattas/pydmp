from pydmp.wire.pages._legacy import parse_user_profiles
from tests.pages import page_payload


def test_user_profiles_short_record_name_fallback() -> None:
    # Short record (<49 chars) should use name from index 30+
    item = "001" + "C3000000" + "C3000000" + "001" + "MENUOPTS" + "SHORTNAME"
    resp = parse_user_profiles(page_payload("*U" + item + "\x1e----", "U"))
    assert resp.profiles
    assert resp.profiles[0].name.endswith("SHORTNAME")
