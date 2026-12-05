"""User verbs: get-users, get-profiles and check-code."""

import json
from dataclasses import asdict

import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp.profile import UserProfile
from pydmp.user import UserCode
from tests.fakes import CliPanel, ConfigFactory, MinimalPanel, make_user_code

_USER = UserCode(
    number="0001",
    code="1234",
    pin="",
    profiles=("001", "002", "003", "004"),
    temp_date="010125",
    exp_date="0900",
    start_date="010125",
    end_date="310125",
    flags="YYN",
    active=True,
    temporary=False,
    name="USER",
)
_PROFILE = UserProfile(
    number="001",
    areas_mask="C3000000",
    access_areas_mask="C3000000",
    output_group="001",
    menu_options="MENUOPTS",
    rearm_delay="005",
    name="ADMIN",
)


class _UsersPanel(MinimalPanel):
    async def get_user_codes(self) -> list[UserCode]:
        return [_USER]

    async def get_user_profiles(self) -> list[UserProfile]:
        return [_PROFILE]

    async def check_code(self, code: str, *, include_pin: bool = True) -> UserCode | None:
        del include_pin
        return make_user_code() if code == "1234" else None


@pytest.mark.parametrize(
    ("command", "expected_text", "record"),
    [
        ("get-users", "Users", _USER),
        ("get-profiles", "Profiles", _PROFILE),
    ],
)
@pytest.mark.parametrize("as_json", [False, True])
def test_cli_get_users_profiles(
    cli_panel: CliPanel,
    cli_cfg: ConfigFactory,
    *,
    command: str,
    expected_text: str,
    record: UserCode | UserProfile,
    as_json: bool,
) -> None:
    cli_panel(_UsersPanel)
    cfg = cli_cfg()
    args = ["-c", str(cfg), command] + (["--json"] if as_json else [])
    res = CliRunner().invoke(cli.cli, args)
    assert res.exit_code == 0
    if as_json:
        key = command.removeprefix("get-")
        assert json.loads(res.output) == json.loads(json.dumps({"ok": True, key: [asdict(record)]}))
    else:
        assert expected_text in res.output


@pytest.mark.parametrize(
    ("code", "found"),
    [
        ("1234", True),
        ("9999", False),
    ],
)
@pytest.mark.parametrize("as_json", [False, True])
def test_cli_check_code(cli_panel: CliPanel, cli_cfg: ConfigFactory, code: str, *, as_json: bool, found: bool) -> None:
    cli_panel(_UsersPanel)
    cfg = cli_cfg()
    args = ["-c", str(cfg), "check-code", "--code", code] + (["--json"] if as_json else [])
    res = CliRunner().invoke(cli.cli, args)
    assert res.exit_code == 0
    if as_json:
        user = asdict(make_user_code()) if found else None
        assert json.loads(res.output) == json.loads(json.dumps({"ok": True, "found": found, "user": user}))
    else:
        assert ("Match" in res.output) if found else ("No match" in res.output)


def test_cli_check_code_prompts_for_code(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    """PYDMP-015: code is no longer a positional argv argument; it is prompted securely."""
    cli_panel(_UsersPanel)
    cfg = cli_cfg()
    r = CliRunner().invoke(cli.cli, ["-c", str(cfg), "check-code"], input="1234\n")
    assert r.exit_code == 0
    assert "Match" in r.output
