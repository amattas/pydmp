"""User verbs: get-users, get-profiles, check-code and the hazardous write-user."""

import json
from dataclasses import replace

import click
import pytest
from click.testing import CliRunner

import pydmp.cli as cli
import pydmp.cli.users as cli_users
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


_WRITTEN: list[UserCode] = []
_EVENTS: list[str] = []


class _UsersPanel(MinimalPanel):
    async def connect(self, host: str, account_number: str, remote_key: str) -> None:
        del host, account_number, remote_key
        _EVENTS.append("connect")

    async def get_user_codes(self) -> list[UserCode]:
        return [_USER]

    async def write_user(self, user: UserCode) -> None:
        _WRITTEN.append(user)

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


@pytest.mark.parametrize(
    ("argv", "answers", "written"),
    [
        pytest.param(("check-code",), ("1234",), None, id="check-code"),
        # write-user --pin: a hidden, confirmed prompt for the code, then one for the PIN; no option takes either.
        pytest.param(
            ("--allow-hazardous", "write-user", "1", "--pin", "--json"),
            ("482913", "482913", "7531", "7531"),
            replace(_USER, code="482913", pin="7531"),
            id="write-user-code-and-pin",
        ),
    ],
)
def test_cli_prompts_for_secrets(
    cli_panel: CliPanel,
    cli_cfg: ConfigFactory,
    monkeypatch: pytest.MonkeyPatch,
    *,
    argv: tuple[str, ...],
    answers: tuple[str, ...],
    written: object,
) -> None:
    """PYDMP-015: codes and PINs are never argv values; they are prompted securely."""
    _WRITTEN.clear()
    _EVENTS.clear()
    secret = cli_users._secret

    def recorded_secret(label: str) -> str:
        _EVENTS.append("prompt")
        return secret(label)

    monkeypatch.setattr(cli_users, "_secret", recorded_secret)
    cli_panel(_UsersPanel)
    r = CliRunner().invoke(cli.cli, ["-c", str(cli_cfg()), *argv], input="".join(f"{answer}\n" for answer in answers))
    assert r.exit_code == 0, r.output
    if written is None:
        assert "Match" in r.output
        return
    assert [written] == _WRITTEN
    # Typed before the session opens: no secret entry can outlast the panel's idle timeout.
    assert _EVENTS == ["prompt", "prompt", "connect"]
    assert json.loads(r.stdout) == {"ok": True, "action": "write-user", "user": 1}
    assert [answer for answer in answers if answer in r.output] == []
    command = cli.cli.commands["write-user"]
    takes_value = [p.name for p in command.params if isinstance(p, click.Option) and not p.is_flag]
    assert {"code", "pin"} & set(takes_value) == set()


class _OddPinPanel(_UsersPanel):
    async def get_user_codes(self) -> list[UserCode]:
        return [replace(_USER, pin="56")]


def test_cli_write_user_keeps_only_a_pin_it_could_write(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    # A stored PIN write_user() would refuse (not empty or 4-6 digits) is never re-sent: the error names --pin.
    _WRITTEN.clear()
    cli_panel(_OddPinPanel)
    argv = ["-c", str(cli_cfg()), "--allow-hazardous", "write-user", "1", "--json"]
    r = CliRunner().invoke(cli.cli, argv, input="482913\n482913\n")
    assert r.exit_code == 16, r.output
    assert json.loads(r.stdout)["error"].startswith("write-user: the user's PIN cannot be kept")
    assert _WRITTEN == []
