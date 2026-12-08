"""The ``pydmp`` group, config handling, the shared runner contract and the read/arm/disarm verbs."""

import json
import logging
import os
import runpy
import sys
from dataclasses import asdict, replace
from datetime import date, datetime
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

import pytest
from click.testing import CliRunner

import pydmp
import pydmp.cli as cli
from pydmp import DEFAULT_PORT, Area, AreaInfo, AreaState, Output, PanelSnapshot, __version__, _config, exceptions
from pydmp.cli import _render
from pydmp.events.frame import message_from_body
from pydmp.events.model import EventHistory
from pydmp.events.parser import parse_s3_message
from pydmp.exceptions import DMPError
from pydmp.model.history import HistoryWindow
from pydmp.model.snapshot import FirmwareLevel, Inventory, PanelClock, PanelIdentity, SystemStatus
from pydmp.model.state import OutputState, SystemItemState
from pydmp.wire.codes import AuthFailure, NakCode
from pydmp.wire.replies import Nak, Rejected
from tests import history_rows
from tests.fakes import CliPanel, ConfigFactory, MinimalPanel

if TYPE_CHECKING:
    from pydmp.entities import CommandSender

_DIRECTORY: Final = "<a directory>"
_ARM: Final = ["arm", "1"]
_MQTT: Final = ["mqtt"]
# The bridge against a fake panel that refuses the key, and a broker port nothing listens on.
_MQTT_WRONG_KEY: Final = (
    "panel:\n  host: 127.0.0.1\n  port: FAKE_PORT\n  account: '1'\n  remote_key: WRONGKEY\n"
    "mqtt:\n  broker:\n    host: 127.0.0.1\n    port: 1\n"
)
_LOCKED: Final = "<in an unsearchable directory>"

# Every registered panel verb (all non-hidden commands except 'listen') with a minimal valid argv tail.
_PANEL_COMMANDS = [
    ("arm", ["1"]),
    ("set-zone-bypass", ["5"]),
    ("set-zone-restore", ["5"]),
    ("get-users", []),
    ("get-profiles", []),
    ("get-outputs", []),
    ("sensor-reset", []),
    ("silence-alarm", []),
    ("check-code", ["--code", "1234"]),
    ("disarm", ["1"]),
    ("set-output", ["1", "on"]),
    ("get-areas", []),
    ("get-zones", []),
    ("system", ["identity"]),
    ("system", ["status"]),
    ("system", ["inventory"]),
    ("door-access", ["1"]),
    ("keypad-message", ["1", "hi"]),
    ("get-clock", []),
    ("set-clock", ["--time", "2026-12-06T00:05:09"]),
    ("event-history", ["--older", "60"]),
    ("program", ["zones"]),
    ("program", ["areas"]),
    ("program", ["outputs"]),
    ("program", ["devices"]),
    ("program", ["output-groups"]),
    ("program", ["key-fobs"]),
    ("program", ["holidays"]),
    ("program", ["output-options"]),
    ("write-user", ["9990"]),
    ("delete-user", ["9990"]),
    ("write-profile", ["99"]),
    ("forgive-user", ["9990"]),
]


class _UnmappedError(DMPError):
    """A DMPError subclass the CLI has no exit code for."""


# The CLI exit-code contract (docs/guide/cli.md): 0 success, 1 fallback, 2 click usage errors, one code
# >= 3 per DMPError subclass. Codes are never renumbered; later classes append.
_EXIT_CODES: Final[dict[type[DMPError], int]] = {
    exceptions.DMPConnectionError: 3,
    exceptions.DMPAuthenticationError: 4,
    exceptions.DMPSessionExpiredError: 5,
    exceptions.DMPTimeoutError: 6,
    exceptions.DMPProtocolError: 7,
    exceptions.DMPInvalidResponseError: 8,
    exceptions.DMPCommandError: 9,
    exceptions.DMPCommandRejectedError: 10,
    exceptions.DMPCommandNAKError: 11,
    exceptions.DMPAreaError: 12,
    exceptions.DMPArmRefusedError: 13,
    exceptions.DMPZoneError: 14,
    exceptions.DMPOutputError: 15,
    exceptions.DMPInvalidParameterError: 16,
    exceptions.DMPUnsupportedFirmwareError: 17,
    exceptions.DMPHazardousDisabledError: 18,
    exceptions.DMPDiscoveryError: 19,
}


def _instance(cls: type[Exception]) -> Exception:
    if issubclass(cls, exceptions.DMPUnsupportedFirmwareError):
        return cls(102)
    if issubclass(cls, exceptions.DMPCommandNAKError):
        return cls("sensor_reset", Nak(NakCode.CS if cls is exceptions.DMPArmRefusedError else NakCode.E))
    if issubclass(cls, exceptions.DMPCommandError):
        return cls("sensor_reset", Rejected())
    if issubclass(cls, exceptions.DMPAuthenticationError):
        return cls("boom", reason=AuthFailure.WRONG_KEY)
    return cls("boom")


_ERROR_ROWS = [
    *(pytest.param([command, *extra_args], RuntimeError, 1, id=command) for command, extra_args in _PANEL_COMMANDS),
    *(pytest.param(["sensor-reset"], cls, code, id=cls.__name__) for cls, code in _EXIT_CODES.items()),
    pytest.param(["sensor-reset"], _UnmappedError, 1, id="unmapped-fallback"),
]


@pytest.mark.parametrize(("argv", "error", "exit_code"), _ERROR_ROWS)
def test_cli_commands_emit_json_error_contract_on_failure(
    cli_panel: CliPanel,
    cli_cfg: ConfigFactory,
    caplog: pytest.LogCaptureFixture,
    *,
    argv: list[str],
    error: type[Exception],
    exit_code: int,
) -> None:
    # listen and discover need no panel session; mqtt owns its supervised session (no runner connection).
    registered = {name for name, cmd in cli.cli.commands.items() if not cmd.hidden} - {"listen", "discover", "mqtt"}
    assert registered == {name for name, _ in _PANEL_COMMANDS}
    assert dict(_config.EXIT_CODES) == _EXIT_CODES
    calls: list[object] = []
    raised = _instance(error)

    class FailingPanel(MinimalPanel):
        def __init__(self, port: int = 2011, timeout: float = 10.0, *, allow_hazardous: bool = False) -> None:
            super().__init__(port, timeout, allow_hazardous=allow_hazardous)
            calls.append(("built", port, timeout))

        async def connect(self, host: str, account_number: str, remote_key: str) -> None:
            del host, account_number, remote_key
            raise raised

        async def disconnect(self) -> None:
            calls.append("disconnect")

    cli_panel(FailingPanel)
    caplog.set_level(logging.DEBUG, logger="pydmp.cli")
    cfg = cli_cfg(port=4242, timeout=7.5)
    result = CliRunner().invoke(cli.cli, ["-c", str(cfg), *argv, "--json"])

    assert result.exit_code == exit_code
    code = {"code": str(raised.code)} if isinstance(raised, exceptions.DMPCommandNAKError) else {}
    # A hazardous refusal says how to opt in (docs/guide/cli.md); every other failure is reported as raised.
    text = str(raised)
    if isinstance(raised, exceptions.DMPHazardousDisabledError):
        text = f"refused: {raised.command} is hazardous; re-run with --allow-hazardous"
    assert json.loads(result.output) == {"ok": False, "error": text, **code}
    assert calls == [("built", 4242, 7.5), "disconnect"]
    # The traceback goes to the debug log only, never to the user-facing output.
    assert any(
        r.name == "pydmp.cli._runner" and r.levelno == logging.DEBUG and r.exc_info and r.exc_info[0] is error
        for r in caplog.records
    )


def test_cli_output_alias_removed(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    """The hidden deprecated 'output' command is gone in 2.0; 'set-output' replaces it."""
    cli_panel(MinimalPanel)  # never touch the network, whichever way the command resolves
    help_result = CliRunner().invoke(cli.cli, ["--help"])
    assert "set-output" in help_result.output

    result = CliRunner().invoke(cli.cli, ["-c", str(cli_cfg()), "output", "1", "on", "--json"])

    assert result.exit_code == 2
    assert "No such command 'output'" in result.output


def test_cli_help_sections() -> None:
    r = CliRunner().invoke(cli.cli, ["--help"])
    assert r.exit_code == 0
    assert "Panel Control" in r.output
    assert "Status & Query" in r.output
    # Every command sits in a named section, so none falls through to "Other Commands".
    assert "Other Commands" not in r.output


@pytest.mark.parametrize(
    ("content", "expected", "argv", "exit_code"),
    [
        pytest.param("[1, 2, 3]", "Invalid config", _ARM, 1, id="invalid-shape"),
        pytest.param(None, "Config file not found", _ARM, 1, id="missing-file"),
        # A tab-indented key line is a YAML error whose source snippet would echo the remote key or, in the
        # bridge's mqtt: section, the broker password.
        pytest.param(
            "panel:\n  host: h\n  remote_key: SECRET12\nmqtt:\n  broker:\n\tpassword: SECRET12\n",
            "Error parsing config: line 6, column 1",
            _ARM,
            1,
            id="bad-yaml",
        ),
        pytest.param(
            "panel:\n  host: h\n  account: '1'\n  port: abc\n", "Invalid config: 'port'", _ARM, 1, id="bad-number"
        ),
        pytest.param("panel:\n  host:\n  account: '1'\n", "Invalid config", _ARM, 1, id="null-host"),
        pytest.param("panel:\n  host: ''\n  account: '1'\n", "Invalid config", _ARM, 1, id="empty-host"),
        pytest.param(
            "panel:\n  host: h\n  account: '1'\n  port: 2011.5\n", "Invalid config: 'port'", _ARM, 1, id="port-fraction"
        ),
        pytest.param(_DIRECTORY, "Cannot read config file", _ARM, 1, id="directory"),
        pytest.param(b"panel:\n  host: \xff\xfe\n", "Cannot read config file", _ARM, 1, id="not-utf8"),
        # Valid YAML whose timestamp-shaped scalar is an impossible date: datetime raises ValueError.
        pytest.param(
            "panel:\n  host: h\n  account: '1'\n  remote_key: 2020-13-45\n",
            "Error parsing config",
            _ARM,
            1,
            id="bad-timestamp",
        ),
        # The config's parent directory cannot be searched, so even a stat of the file fails (EACCES).
        pytest.param(_LOCKED, "Cannot read config file", _ARM, 1, id="permission-denied"),
        # Only verbs that open a panel session read the key: 'listen' runs with an unresolvable key reference.
        pytest.param(
            "panel:\n  host: h\n  account: '1'\n  remote_key: {env: PYDMP_TEST_UNSET_KEY}\n",
            "Usage: cli listen",
            ["listen", "--help"],
            0,
            id="listen-unset-key-ref",
        ),
        # pydmp mqtt runs pydmp.mqtt.__main__.main: a bad mqtt: section is a config error (exit 1)...
        pytest.param(
            "panel:\n  host: h\n  account: '1'\n  remote_key: SECRET12\nmqtt:\n  broker:\n    port: 1883\n",
            "Error: Invalid config: missing required key 'mqtt.broker.host'",
            _MQTT,
            1,
            id="mqtt-config-invalid",
        ),
        # A Serial 3 listener address that cannot be bound (not local here; or a port in use) is a config error.
        pytest.param(
            "panel:\n  host: 127.0.0.1\n  port: 1\n  account: '1'\n  remote_key: K\n"
            "mqtt:\n  broker:\n    host: 127.0.0.1\n    port: 1\n  listener:\n    host: 203.0.113.9\n",
            "Error: Invalid config: cannot listen on 'mqtt.listener' 203.0.113.9:5001",
            _MQTT,
            1,
            id="mqtt-listener-bind",
        ),
        # ...and a refused key ends the bridge with the DMPAuthenticationError exit code.
        pytest.param(
            _MQTT_WRONG_KEY, "Error: login refused by panel (-VC): Invalid remote key.", _MQTT, 4, id="mqtt-auth-failed"
        ),
    ],
)
def test_cli_config_errors(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    *,
    content: str | bytes | None,
    expected: str,
    argv: list[str],
    exit_code: int,
) -> None:
    cfg = tmp_path / "cfg.yaml"
    if isinstance(content, str) and "FAKE_PORT" in content:
        fake = request.getfixturevalue("make_fake_panel")()
        content = content.replace("FAKE_PORT", str(fake.port))
    if content == _DIRECTORY:
        cfg.mkdir()
    elif content == _LOCKED:
        if sys.platform == "win32" or os.geteuid() == 0:
            pytest.skip("directory permissions do not deny access here")
        cfg = tmp_path / "locked" / "cfg.yaml"
        cfg.parent.mkdir()
        cfg.write_text("panel:\n  host: h\n  account: '1'\n")
        cfg.parent.chmod(0)
    elif isinstance(content, bytes):
        cfg.write_bytes(content)
    elif content is not None:
        cfg.write_text(content)
    try:
        out = CliRunner().invoke(cli.cli, ["-c", str(cfg), *argv])
    finally:
        cfg.parent.chmod(0o700)
    assert out.exit_code == exit_code
    assert out.exc_info is not None
    assert out.exc_info[0] is SystemExit  # a clean exit, never an escaped exception
    assert expected in out.output
    assert "SECRET12" not in out.output
    assert "2020-13-45" not in out.output


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        pytest.param(None, "pydmp group", id="outside-group"),
        pytest.param(["arm", "1,x"], "not a comma-separated list of area numbers", id="arm-bad-areas"),
        pytest.param(
            ["--allow-hazardous", "write-profile", "1", "--arm-areas", "1,x"],
            "not a comma-separated list of area numbers",
            id="write-profile-bad-areas",
        ),
    ],
)
def test_cli_usage_errors_never_build_a_panel(
    cli_panel: CliPanel, cli_cfg: ConfigFactory, argv: list[str] | None, expected: str
) -> None:
    built: list[int] = []

    class RecordingPanel(MinimalPanel):
        def __init__(self, port: int = 2011, timeout: float = 10.0, *, allow_hazardous: bool = False) -> None:
            super().__init__(port, timeout, allow_hazardous=allow_hazardous)
            built.append(port)

    cli_panel(RecordingPanel)
    if argv is None:
        out = CliRunner().invoke(cli.cli.commands["get-areas"], [])
    else:
        out = CliRunner().invoke(cli.cli, ["-c", str(cli_cfg()), *argv])
    assert out.exit_code == 2
    assert expected in out.output
    assert built == []


def _area(panel: object, info: AreaInfo) -> Area:
    area = Area(cast("CommandSender", panel), info.number)
    area.update_from(info)
    return area


class _Zone:
    def __init__(self, n: int, name: str, state: str, *, normal: bool = False, fault: bool = False) -> None:
        self.number = n
        self.name = name
        self.state = state
        self.is_normal = normal
        self.is_bypassed = False
        self.has_fault = fault

    def to_dict(self) -> dict[str, object]:
        return {"number": self.number, "name": self.name, "state": self.state}


_IDENTITY = PanelIdentity(
    mac="000b9402c5a9",
    serial="00035FE1",
    model="X150",
    firmware_level=FirmwareLevel(213),
    build_date=date(2021, 12, 17),
)
_SYSTEM = SystemStatus(ac_power=SystemItemState.TROUBLE, battery=SystemItemState.NORMAL)
_INVENTORY = Inventory(areas=2, zones=3, users=25, unlabelled=(4, 7))
_CLOCK = PanelClock(local_time=datetime.fromisoformat("2026-12-04T14:30:05"), weekday=6, offset_code=5)
# The type code is panel text holding a stray Rich closing tag: it must print literally, never as markup.
_HISTORY_EVENT = replace(
    parse_s3_message(message_from_body("    1", history_rows.ALARM[12:], minutes_ago=12)),
    is_replay=True,
    type_code="[/x]",
)
_HISTORY = EventHistory(window=HistoryWindow(older_minutes=60), count=2, events=(_HISTORY_EVENT,))


class _StatusPanel(MinimalPanel):
    async def arm_areas(self, areas: list[int], **kwargs: object) -> None:
        del areas, kwargs

    async def disarm_areas(self, areas: list[int]) -> None:
        del areas

    async def refresh(self) -> PanelSnapshot:
        return PanelSnapshot()

    async def get_areas(self) -> list[Area]:
        return [
            _area(
                self,
                AreaInfo(number=1, name="A1", state=AreaState.DISARMED, in_alarm=False, in_schedule=False, late=False),
            ),
            _area(
                self, AreaInfo(number=2, name="A2", state=AreaState.ARMED, in_alarm=True, in_schedule=False, late=True)
            ),
        ]

    async def get_zones(self) -> list[_Zone]:
        return [_Zone(1, "Z1", "N", normal=True), _Zone(2, "Z2", "O", fault=True)]

    async def get_outputs(self) -> list[Output]:
        panel = cast("CommandSender", self)
        return [Output(panel, n, name=f"Out{n}", state=OutputState.STEADY) for n in (1, 2)]

    async def sensor_reset(self) -> None:
        return None

    @property
    def identity(self) -> PanelIdentity:
        return _IDENTITY

    async def get_system_status(self) -> SystemStatus:
        return _SYSTEM

    async def get_inventory(self) -> Inventory:
        return _INVENTORY

    async def door_access(self, door: int) -> None:
        del door

    async def keypad_message(self, keypad: int, text: str) -> None:
        del keypad, text

    async def get_clock(self) -> PanelClock:
        return _CLOCK

    async def get_event_history(self, window: HistoryWindow) -> EventHistory:
        assert window == _HISTORY.window
        return _HISTORY

    async def set_clock(self, when: datetime, *, offset_code: int | None = None) -> None:
        del when, offset_code


# get-outputs --json rows are Output.to_dict() (migration: outputs, entry 7).
_OUTPUTS_JSON = [
    {"selector": f"{n:03d}", "number": n, "name": f"Out{n}", "state": "S", "is_on": True, "is_off": False}
    for n in (1, 2)
]
_AREA_FLAGS = ("in_alarm", "in_schedule", "late", "is_armed", "is_disarmed")
_AREAS_JSON = [
    {
        "number": 1,
        "name": "A1",
        "state": "D",
        **dict(zip(_AREA_FLAGS, (False, False, False, False, True), strict=True)),
    },
    {"number": 2, "name": "A2", "state": "A", **dict(zip(_AREA_FLAGS, (True, False, True, True, False), strict=True))},
]


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        pytest.param(["arm", "1,2"], "Arming areas", id="arm-text"),
        pytest.param(["disarm", "1"], "Disarming area", id="disarm-text"),
        pytest.param(["get-outputs"], ("Outputs", "001", "Steady"), id="get-outputs-text"),
        pytest.param(["sensor-reset"], "Sensor reset", id="sensor-reset-text"),
        pytest.param(["get-areas"], ("Connecting to panel", "Areas", "Armed", "Alarm", "Late"), id="get-areas-text"),
        pytest.param(["get-zones"], ("Connecting to panel", "Zones"), id="get-zones-text"),
        # System status ?WS labels: R/N normal, T trouble, - not used.
        pytest.param(["system", "status"], ("AC power", "Trouble", "Battery", "Normal", "Not used"), id="status-text"),
        pytest.param(["disarm", "1", "--json"], {"ok": True, "action": "disarm", "areas": [1]}, id="disarm-json"),
        pytest.param(["get-areas", "--json"], {"ok": True, "areas": _AREAS_JSON}, id="get-areas-json"),
        pytest.param(["get-outputs", "--json"], {"ok": True, "outputs": _OUTPUTS_JSON}, id="get-outputs-json"),
        pytest.param(["sensor-reset", "--json"], {"ok": True, "action": "sensor_reset"}, id="sensor-reset-json"),
        pytest.param(
            ["system", "identity", "--json"], {"ok": True, "identity": _IDENTITY.to_dict()}, id="identity-json"
        ),
        pytest.param(["system", "status", "--json"], {"ok": True, "system": _SYSTEM.to_dict()}, id="status-json"),
        pytest.param(
            ["system", "inventory", "--json"], {"ok": True, "inventory": _INVENTORY.to_dict()}, id="inventory-json"
        ),
        pytest.param(["door-access", "1"], "Door 1 access granted", id="door-access-text"),
        pytest.param(["keypad-message", "1", "hi"], "Message sent to keypad 1", id="keypad-message-text"),
        pytest.param(["get-clock", "--json"], {"ok": True, "clock": _CLOCK.to_dict()}, id="get-clock-json"),
        # Get time / event history: the panel's count and the events read, each a replay.
        pytest.param(
            ["event-history", "--older", "60"],
            ("1 of 2 events", "[/x] a=", "replay, 12 min ago"),
            id="event-history-text",
        ),
        pytest.param(
            ["event-history", "--older", "60", "--json"],
            {"ok": True, "count": 2, "events": [json.loads(json.dumps(asdict(_HISTORY_EVENT)))]},
            id="event-history-json",
        ),
        # Set time !D: the panel always answers +D and a zz other than its own shifts the time written, so the verb
        # reports what it sent (time and offset code), never a claimed result.
        pytest.param(
            ["set-clock", "--time", "2026-12-06T00:05:09", "--offset-code", "3", "--json"],
            {"ok": True, "action": "set-clock", "time": "2026-12-06T00:05:09", "offset_code": 3},
            id="set-clock-offset-json",
        ),
        pytest.param(
            ["set-clock", "--time", "2026-12-06T00:05:09", "--offset-code", "3"],
            "Sent !D for 2026-12-06T00:05:09 with offset code 3",
            id="set-clock-offset-text",
        ),
        pytest.param(
            ["set-clock", "--time", "2026-12-06T00:05:09", "--json"],
            {"ok": True, "action": "set-clock", "time": "2026-12-06T00:05:09", "offset_code": None},
            id="set-clock-echo-json",
        ),
    ],
)
def test_cli_command_success(
    cli_panel: CliPanel, cli_cfg: ConfigFactory, argv: list[str], expected: str | tuple[str, ...] | dict[str, object]
) -> None:
    cli_panel(_StatusPanel)
    r = CliRunner().invoke(cli.cli, ["-c", str(cli_cfg()), *argv])
    assert r.exit_code == 0
    if isinstance(expected, dict):
        assert json.loads(r.output) == expected
    else:
        for text in (expected,) if isinstance(expected, str) else expected:
            assert text in r.output


def test_cli_quiet_and_debug_flags_via_arm(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    cli_panel(_StatusPanel)
    cfg = cli_cfg(top_level=True)
    r_quiet = CliRunner().invoke(cli.cli, ["-q", "-c", str(cfg), "arm", "1"])  # quiet
    assert r_quiet.exit_code == 0

    r_debug = CliRunner().invoke(cli.cli, ["-d", "-c", str(cfg), "arm", "1"])  # debug
    assert r_debug.exit_code == 0


def test_fmt_ddmmyy_valid_and_invalid() -> None:
    assert _render.fmt_ddmmyy("010125") == "01 Jan 2025"
    assert _render.fmt_ddmmyy("000000") == ""
    assert _render.fmt_ddmmyy(None) == ""
    assert _render.fmt_ddmmyy("bad") == ""


def test_normalize_config_shapes() -> None:
    def settings(*, remote_key: str = "SECRETKEY", timeout: float = _config.DEFAULT_TIMEOUT) -> _config.PanelSettings:
        return _config.PanelSettings(host="h", account="1", remote_key=remote_key, port=DEFAULT_PORT, timeout=timeout)

    # panel mapping
    raw = {"panel": {"host": "h", "account": "1", "remote_key": "SECRETKEY", "port": "", "timeout": 5}}
    cfg = _config._normalize_config(raw)
    assert cfg == settings(timeout=5.0)
    assert "SECRETKEY" not in repr(cfg)

    # top-level mapping, and the one-element list of it
    raw2 = {"host": "h", "account": "1", "remote_key": "SECRETKEY"}
    assert _config._normalize_config(raw2) == _config._normalize_config([raw2]) == settings()

    # an integral float port (1.x accepted it) is that port
    assert _config._normalize_config({**raw2, "port": float(DEFAULT_PORT)}) == settings()

    # 'remote_key:' with no value is a blank key, not the text 'None'
    assert _config._normalize_config({"host": "h", "account": "1", "remote_key": None}) == settings(remote_key="")


def test_cli_version_short_flag(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    r = CliRunner().invoke(cli.cli, ["-v"])  # short version flag
    assert r.exit_code == 0
    assert __version__ in r.output

    # 'python -m pydmp.cli' runs the same group
    monkeypatch.setattr(sys, "argv", ["pydmp", "-v"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("pydmp.cli", run_name="__main__")
    assert exited.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_runtime_version_unreadable_pyproject_raises_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_dist(name: str) -> None:
        raise PackageNotFoundError(name)

    def _no_read(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
        del encoding, errors
        raise FileNotFoundError(self)

    monkeypatch.setattr(pydmp, "_dist_version", _no_dist)
    monkeypatch.setattr(Path, "read_text", _no_read)
    with pytest.raises(RuntimeError, match="version"):
        pydmp._runtime_version()
