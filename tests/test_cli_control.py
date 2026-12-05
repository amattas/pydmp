"""Control verbs: arm, set-output and zone bypass/restore."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import click
import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp.cli._runner import EXIT_CODES
from pydmp.exceptions import DMPOutputError, DMPZoneError
from pydmp.testing import Scenario
from pydmp.wire.codes import NakCode
from pydmp.wire.replies import Nak
from tests.fakes import CONNECT_FRAMES, CliPanel, ConfigFactory, MinimalPanel

if TYPE_CHECKING:
    from pydmp.model.state import OutputState
    from pydmp.testing import FakePanel

# The CLI config's remote key "K", as the panel compares it (Login !V2: right-padded to 8 bytes).
_CLI_PANEL = Scenario(key="K".ljust(8))
# Outputs ?WQ<sss>: the default scenario's one re-send walk (001, 002, D01; then D01 repeats; re-send-last
# paging is docs/protocol.md open item 4 [bench]).
_DEFAULT_WQ_WALK = (b"?WQ001", b"?WQD01")


class _Out:
    #: The output calls run, in order (a mode letter or "toggle"); ``test_cli_set_output`` clears it.
    called: list[str] = []  # noqa: RUF012 -- shared on purpose, so the test sees what ran

    def __init__(self, selector: int | str) -> None:
        self.selector = f"{selector:03d}" if isinstance(selector, int) else selector
        self.name = f"Output {selector}"

    async def set_mode(self, mode: OutputState) -> None:
        self.called.append(mode.value)

    async def toggle(self) -> None:
        self.called.append("toggle")


class _Panel(MinimalPanel):
    """Fake panel whose outputs record the call run."""

    def output(self, selector: int | str) -> _Out:
        return _Out(selector)

    async def get_outputs(self) -> list[_Out]:
        return []


class _FailingOut(_Out):
    async def set_mode(self, mode: OutputState) -> None:
        del mode
        raise DMPOutputError("set_output", Nak(NakCode.Q))


class _FailingOutputPanel(_Panel):
    def output(self, selector: int | str) -> _Out:
        return _FailingOut(selector)


_OUTPUT_REFUSED = "set_output refused by panel (-Q): Unable to send output command."
_OUTPUT_METHODS = {"on": "S", "off": "O", "pulse": "P", "toggle": "toggle"}


class _BadParameterPanel(_Panel):
    def output(self, selector: int | str) -> _Out:
        raise click.BadParameter(f"no output {selector}")


class _AbortPanel(_Panel):
    def output(self, selector: int | str) -> _Out:
        del selector
        raise click.Abort


class _FailingConnectPanel(MinimalPanel):
    async def connect(self, host: str, account_number: str, remote_key: str) -> None:
        del host, account_number, remote_key
        raise RuntimeError("boom")


def test_cli_arm_json(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    recorded: dict[str, object] = {}

    class P(MinimalPanel):
        async def arm_areas(
            self,
            areas: list[int] | tuple[int, ...],
            *,
            bypass_faulted: bool = False,
            force_arm: bool = False,
            instant: bool | None = None,
        ) -> None:
            recorded["areas"] = list(areas)
            recorded["bypass"] = bypass_faulted
            recorded["force"] = force_arm
            recorded["instant"] = instant

    cli_panel(P)
    cfg = cli_cfg()
    r = CliRunner().invoke(
        cli.cli,
        ["-c", str(cfg), "arm", "1,2", "--bypass-faulted", "--no-instant", "--json"],
    )
    assert r.exit_code == 0
    assert json.loads(r.output) == {
        "ok": True,
        "action": "arm",
        "areas": [1, 2],
        "bypass_faulted": True,
        "force_arm": False,
        "instant": False,
    }
    assert recorded == {"areas": [1, 2], "bypass": True, "force": False, "instant": False}


@pytest.mark.parametrize(
    ("panel", "argv", "exit_code", "expected"),
    [
        pytest.param(_Panel, ["3", "pulse"], 0, "Setting output 003 to pulse", id="text-ok"),
        pytest.param(_Panel, ["4", "toggle"], 0, "Setting output 004 to toggle", id="text-toggle"),
        pytest.param(
            _Panel,
            ["1", "on", "--json"],
            0,
            {"ok": True, "action": "output", "output": "001", "mode": "on"},
            id="json-ok",
        ),
        pytest.param(
            _Panel,
            ["2", "off", "--json"],
            0,
            {"ok": True, "action": "output", "output": "002", "mode": "off"},
            id="json-off",
        ),
        pytest.param(
            _FailingOutputPanel,
            ["1", "on", "--json"],
            EXIT_CODES[DMPOutputError],
            {"ok": False, "error": _OUTPUT_REFUSED, "code": "Q"},
            id="json-error",
        ),
        pytest.param(_FailingConnectPanel, ["1", "on"], 1, "boom", id="text-error"),
        # Outputs !Q selectors: an invalid one is a usage error, before the panel is contacted (no "boom").
        pytest.param(_FailingConnectPanel, ["Z01", "on"], 2, "Invalid value", id="bad-selector-before-connect"),
        # click's own exceptions keep click's handling: usage text and exit 2, 'Aborted!' and exit 1.
        pytest.param(_BadParameterPanel, ["1", "on", "--json"], 2, "Invalid value: no output 001", id="bad-parameter"),
        pytest.param(_AbortPanel, ["1", "on", "--json"], 1, "Aborted!", id="abort"),
    ],
)
def test_cli_set_output(
    cli_panel: CliPanel,
    cli_cfg: ConfigFactory,
    *,
    panel: type[MinimalPanel],
    argv: list[str],
    exit_code: int,
    expected: str | dict[str, object],
) -> None:
    _Out.called.clear()
    cli_panel(panel)
    r = CliRunner().invoke(cli.cli, ["-c", str(cli_cfg()), "set-output", *argv])
    # Exactly the output method named by the mode ran, and only on success.
    assert _Out.called == ([_OUTPUT_METHODS[argv[1]]] if exit_code == 0 else [])
    assert r.exit_code == exit_code
    assert r.exc_info is None or r.exc_info[0] in (SystemExit, None)
    assert "Traceback" not in r.output
    if isinstance(expected, dict):
        assert json.loads(r.output) == expected
    else:
        assert expected in r.output


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("fake_panel", [_CLI_PANEL], indirect=True)
@pytest.mark.parametrize(
    ("argv", "script", "exit_code", "expected"),
    [
        pytest.param(
            ["set-zone-bypass", "5"],
            ("!X005", "+X"),
            0,
            {"ok": True, "action": "set-zone-bypass", "zone": 5},
            id="bypass-ack",
        ),
        pytest.param(
            ["set-zone-restore", "5"],
            ("!Y005", "+Y"),
            0,
            {"ok": True, "action": "set-zone-restore", "zone": 5},
            id="restore-ack",
        ),
        pytest.param(
            ["set-zone-bypass", "5"],
            ("!X005", "-XU"),
            EXIT_CODES[DMPZoneError],
            {"ok": False, "error": "bypass_zone refused by panel (-XU): Unused zone.", "code": "XU"},
            id="bypass-nak",
        ),
        pytest.param(
            ["set-zone-restore", "5"],
            ("!Y005", "-YU"),
            EXIT_CODES[DMPZoneError],
            {"ok": False, "error": "restore_zone refused by panel (-YU): Unused zone.", "code": "YU"},
            id="restore-nak",
        ),
        pytest.param(["set-zone-bypass", "5"], ("!X005", "+X"), 0, "Zone 5 bypassed", id="bypass-ack-text"),
        pytest.param(["set-zone-restore", "5"], ("!Y005", "+Y"), 0, "Zone 5 restored", id="restore-ack-text"),
        # Disarm !O: one command for the whole area list.
        pytest.param(
            ["disarm", "1,2"],
            ("!O0102", "+O"),
            0,
            {"ok": True, "action": "disarm", "areas": [1, 2]},
            id="disarm-area-list",
        ),
        # Outputs !Q: a door selector and the temporal mode; the JSON output field is the selector.
        pytest.param(
            ["set-output", "D01", "temporal"],
            ("!QD01T", "+Q"),
            0,
            {"ok": True, "action": "output", "output": "D01", "mode": "temporal"},
            id="set-output-door-temporal",
        ),
        # Outputs !Q: alarm silence is !Q000O.
        pytest.param(["silence-alarm"], ("!Q000O", "+Q"), 0, {"ok": True, "action": "silence-alarm"}, id="silence"),
        # toggle reads the outputs once first: output 001 reads back O, so it turns on.
        pytest.param(
            ["set-output", "1", "toggle"],
            ("!Q001S", "+Q"),
            0,
            {"ok": True, "action": "output", "output": "001", "mode": "toggle"},
            id="set-output-toggle-reads-first",
        ),
    ],
)
def test_cli_control_over_fake(
    fake_panel: FakePanel,
    cli_cfg: ConfigFactory,
    *,
    argv: list[str],
    script: tuple[str, str],
    exit_code: int,
    expected: str | dict[str, object],
) -> None:
    """The real panel over the fake: the reply token decides the outcome, decoded on the genuine path."""
    fake_panel.script(*script)
    cfg = cli_cfg(host=fake_panel.host, port=fake_panel.port)
    as_json = isinstance(expected, dict)
    res = CliRunner().invoke(cli.cli, ["-c", str(cfg), *argv] + (["--json"] if as_json else []))
    assert res.exit_code == exit_code, res.output
    # The command is the first request after the login and identity read; only toggle walks ?WQ before it, and once.
    reads = _DEFAULT_WQ_WALK if argv[-1] == "toggle" else ()
    sent = fake_panel.requests[CONNECT_FRAMES : CONNECT_FRAMES + 1 + len(reads)]
    assert tuple(r[6:-1] for r in sent) == (*reads, script[0].encode())
    if isinstance(expected, dict):
        assert json.loads(res.output) == expected
    else:
        assert expected in res.output


@pytest.mark.parametrize("fake_panel", [_CLI_PANEL], indirect=True)
@pytest.mark.parametrize("command", ["get-areas", "get-zones"])
def test_cli_status_reads_no_outputs(fake_panel: FakePanel, cli_cfg: ConfigFactory, command: str) -> None:
    """get-areas/get-zones keep the 1.x ?WA + ?WB scope: a refused ?WQ cannot fail them."""
    fake_panel.script("?WQ001", "--")
    cfg = cli_cfg(host=fake_panel.host, port=fake_panel.port)
    res = CliRunner().invoke(cli.cli, ["-c", str(cfg), command, "--json"])
    assert res.exit_code == 0, res.output
    assert [r for r in fake_panel.requests if r[6:9] == b"?WQ"] == []
