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
from tests.fakes import CliPanel, ConfigFactory, MinimalPanel

if TYPE_CHECKING:
    from pydmp.testing import FakePanel

# The CLI config's remote key "K", as the panel compares it (Login !V2: right-padded to 8 bytes).
_CLI_PANEL = Scenario(key="K".ljust(8))


class _Out:
    #: The output methods run, in order; ``test_cli_set_output`` clears it.
    called: list[str] = []  # noqa: RUF012 -- shared on purpose, so the test sees what ran

    def __init__(self, num: int) -> None:
        self.number = num
        self.name = f"Output {num}"

    async def turn_on(self) -> None:
        self.called.append("turn_on")

    async def turn_off(self) -> None:
        self.called.append("turn_off")

    async def pulse(self) -> None:
        self.called.append("pulse")

    async def toggle(self) -> None:
        self.called.append("toggle")


class _Panel(MinimalPanel):
    """Fake panel whose outputs record the method run."""

    async def get_output(self, n: int) -> _Out:
        return _Out(n)


class _FailingOut(_Out):
    async def turn_on(self) -> None:
        raise DMPOutputError("set_output", Nak(NakCode.Q))


class _FailingOutputPanel(_Panel):
    async def get_output(self, n: int) -> _Out:
        return _FailingOut(n)


_OUTPUT_REFUSED = "set_output refused by panel (-Q): Unable to send output command."
_OUTPUT_METHODS = {"on": "turn_on", "off": "turn_off", "pulse": "pulse", "toggle": "toggle"}


class _BadParameterPanel(_Panel):
    async def get_output(self, n: int) -> _Out:
        raise click.BadParameter(f"no output {n}")


class _AbortPanel(_Panel):
    async def get_output(self, n: int) -> _Out:
        del n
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
        pytest.param(_Panel, ["3", "pulse"], 0, "Setting output 3 to pulse", id="text-ok"),
        pytest.param(_Panel, ["4", "toggle"], 0, "Setting output 4 to toggle", id="text-toggle"),
        pytest.param(
            _Panel,
            ["1", "on", "--json"],
            0,
            {"ok": True, "action": "output", "output": 1, "mode": "on"},
            id="json-ok",
        ),
        pytest.param(
            _Panel,
            ["2", "off", "--json"],
            0,
            {"ok": True, "action": "output", "output": 2, "mode": "off"},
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
        # click's own exceptions keep click's handling: usage text and exit 2, 'Aborted!' and exit 1.
        pytest.param(_BadParameterPanel, ["1", "on", "--json"], 2, "Invalid value: no output 1", id="bad-parameter"),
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
    ("command", "reply", "exit_code", "expected"),
    [
        pytest.param("set-zone-bypass", "+X", 0, {"ok": True, "action": "set-zone-bypass", "zone": 5}, id="bypass-ack"),
        pytest.param(
            "set-zone-restore", "+Y", 0, {"ok": True, "action": "set-zone-restore", "zone": 5}, id="restore-ack"
        ),
        pytest.param(
            "set-zone-bypass",
            "-XU",
            EXIT_CODES[DMPZoneError],
            {"ok": False, "error": "bypass_zone refused by panel (-XU): Unused zone.", "code": "XU"},
            id="bypass-nak",
        ),
        pytest.param(
            "set-zone-restore",
            "-YU",
            EXIT_CODES[DMPZoneError],
            {"ok": False, "error": "restore_zone refused by panel (-YU): Unused zone.", "code": "YU"},
            id="restore-nak",
        ),
        pytest.param("set-zone-bypass", "+X", 0, "Zone 5 bypassed", id="bypass-ack-text"),
        pytest.param("set-zone-restore", "+Y", 0, "Zone 5 restored", id="restore-ack-text"),
    ],
)
def test_cli_zone_bypass_restore(
    fake_panel: FakePanel,
    cli_cfg: ConfigFactory,
    *,
    command: str,
    reply: str,
    exit_code: int,
    expected: str | dict[str, object],
) -> None:
    """The real panel over the fake: the reply token decides the outcome, decoded on the genuine path."""
    fake_panel.script("!X005" if "bypass" in command else "!Y005", reply)
    cfg = cli_cfg(host=fake_panel.host, port=fake_panel.port)
    as_json = isinstance(expected, dict)
    res = CliRunner().invoke(cli.cli, ["-c", str(cfg), command, "5"] + (["--json"] if as_json else []))
    assert res.exit_code == exit_code
    if isinstance(expected, dict):
        assert json.loads(res.output) == expected
    else:
        assert expected in res.output


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize("fake_panel", [_CLI_PANEL], indirect=True)
def test_cli_zone_restore_text_nak_detail(fake_panel: FakePanel, cli_cfg: ConfigFactory) -> None:
    """Restore failure in text mode shows the refusal token and its text."""
    fake_panel.script("!Y009", "-YU")
    cfg = cli_cfg(host=fake_panel.host, port=fake_panel.port)
    r2 = CliRunner().invoke(cli.cli, ["-c", str(cfg), "set-zone-restore", "9"])  # text error
    assert r2.exit_code == EXIT_CODES[DMPZoneError]
    assert "Error: restore_zone refused by panel (-YU): Unused zone." in r2.output
