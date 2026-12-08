"""User verbs: get-users, get-profiles and check-code."""

import json

import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp.model.users import UserCode, UserProfile
from tests.fakes import CliPanel, ConfigFactory, MinimalPanel, make_user_code

_USER = UserCode(
    number=1,
    code="1234",
    pin="",
    profiles=(1, 2),
    expiration_date="310125",
    start_date="010125",
    active=True,
    send_code_to_locks=True,
    temporary=False,
    name="USER",
)
_PROFILE = UserProfile(
    number=1,
    arm_disarm_areas=(1, 2, 5, 32),
    access_areas=(1, 2),
    output_group=1,
    menu_options=(0xFF, 0x0F, 0x00, 0x01),
    schedules=(3,),
    rearm_delay=5,
    inactive_audit_days=30,
    private_doors=(2,),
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
    ("argv", "expected_text", "record"),
    [
        # Named fields: assigned profiles, the send-to-locks flag, dates as sent (their format is not established).
        # Codes and PINs read **** unless the global --show-secrets is given.
        pytest.param(("get-users",), ("Users", "1,2", "Locks", "310125", "****"), _USER.redacted(), id="users"),
        pytest.param(("--show-secrets", "get-users"), ("Users", _USER.code), _USER, id="users-show-secrets"),
        pytest.param(
            ("get-profiles",), ("Profiles", "1,2,5,32", "Schedules", "Doors", "Audit"), _PROFILE, id="profiles"
        ),
    ],
)
@pytest.mark.parametrize("as_json", [False, True])
def test_cli_get_users_profiles(
    cli_panel: CliPanel,
    cli_cfg: ConfigFactory,
    *,
    argv: tuple[str, ...],
    expected_text: tuple[str, ...],
    record: UserCode | UserProfile,
    as_json: bool,
) -> None:
    cli_panel(_UsersPanel)
    cfg = cli_cfg()
    args = ["-c", str(cfg), *argv] + (["--json"] if as_json else [])
    res = CliRunner().invoke(cli.cli, args, env={"COLUMNS": "200"})
    assert res.exit_code == 0
    assert (_USER.code in res.output) == (record is _USER)
    if as_json:
        key = argv[-1].removeprefix("get-")
        expected = {"ok": True, key: [record.to_dict(include_secrets=True)]}
        assert json.loads(res.output) == json.loads(json.dumps(expected))
    else:
        assert all(text in res.output for text in expected_text), res.output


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
    res = CliRunner().invoke(cli.cli, args, env={"COLUMNS": "200"})
    assert res.exit_code == 0
    if as_json:
        # The match's code and PIN are masked, as in get-users.
        user = make_user_code().redacted().to_dict(include_secrets=True) if found else None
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
