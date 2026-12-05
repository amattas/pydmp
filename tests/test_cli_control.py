"""Control verbs: arm, set-output and zone bypass/restore."""

import json

import click
import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp.exceptions import DMPConnectionError, DMPOutputError
from pydmp.protocol import DMPProtocol
from pydmp.wire.spec import Request
from tests.fakes import CliPanel, ConfigFactory, MinimalPanel, PanelResponse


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
    """Fake panel that routes bypass/restore NAK responses through the real
    DMPProtocol.decode_response(), so tests exercise the genuine NAK-detail path
    (PYDMP-023) rather than a stubbed `last_nak_detail`.
    """

    #: Set True on a subclass/instance to make `_send_command` return a genuine NAK.
    nak = False

    def __init__(self, port: int = 2011, timeout: float = 10.0) -> None:
        super().__init__(port, timeout)
        self._protocol = DMPProtocol("1")

    async def _send_command(self, request: Request) -> PanelResponse:
        # Zone bypass / reset !X !Y: success is bare +X/+Y, failure -XU/-YU; a reply carries
        # STX @ SP AAAAA (five characters after the space).
        letter = request.body[1]
        assert letter in "XY"
        token = f"-{letter}U" if self.nak else f"+{letter}"
        raw = ("\x02@     1" + token + "\r").encode()
        return self._protocol.decode_response(raw)

    async def get_output(self, n: int) -> _Out:
        return _Out(n)


class _FailingOut(_Out):
    async def turn_on(self) -> None:
        raise DMPOutputError("fail")


class _FailingOutputPanel(_Panel):
    async def get_output(self, n: int) -> _Out:
        return _FailingOut(n)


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
        pytest.param(_FailingOutputPanel, ["1", "on", "--json"], 1, {"ok": False, "error": "fail"}, id="json-error"),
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


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize(("command", "done"), [("set-zone-bypass", "bypassed"), ("set-zone-restore", "restored")])
def test_cli_zone_bypass_restore_ack(
    cli_panel: CliPanel, cli_cfg: ConfigFactory, command: str, done: str, *, as_json: bool
) -> None:
    """ACK path (no NAK) succeeds for both bypass and restore, text and JSON."""
    cfg = cli_cfg()
    cli_panel(_Panel)  # nak=False by default
    args = ["-c", str(cfg), command, "5"] + (["--json"] if as_json else [])
    res = CliRunner().invoke(cli.cli, args)
    assert res.exit_code == 0
    if as_json:
        assert json.loads(res.output) == {"ok": True, "action": command, "zone": 5}
    else:
        assert done in res.output


class _NakPanel(_Panel):
    nak = True


class _SendFailsPanel(_Panel):
    async def _send_command(self, request: Request) -> PanelResponse:
        del request
        raise DMPConnectionError("boom")


@pytest.mark.parametrize(
    ("panel", "command", "message"),
    [
        (_NakPanel, "set-zone-bypass", "Panel NAK (-XU): bypass zone 5 (undefined)"),
        (_NakPanel, "set-zone-restore", "Panel NAK (-YU): restore zone 5 (undefined)"),
        # A send failure is not a NAK: it keeps Zone's own message.
        (_SendFailsPanel, "set-zone-bypass", "Failed to bypass zone 5: boom"),
    ],
)
def test_cli_zone_bypass_restore_nak_json(
    cli_panel: CliPanel, cli_cfg: ConfigFactory, *, panel: type[_Panel], command: str, message: str
) -> None:
    """NAK path is decoded via the real DMPProtocol.decode_response() and the
    '(-XU)'/'(undefined)' detail rendering in cli/control.py is exercised genuinely
    (PYDMP-023), not through a stubbed last_nak_detail.
    """
    cfg = cli_cfg()
    cli_panel(panel)
    res = CliRunner().invoke(cli.cli, ["-c", str(cfg), command, "5", "--json"])
    assert res.exit_code == 1
    assert json.loads(res.output) == {"ok": False, "error": message}


def test_cli_zone_restore_text_nak_detail(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    """Restore failure with a stubbed NAK detail exercises the text-mode error path."""
    cfg = cli_cfg()

    class P2(_Panel):
        def __init__(self, port: int = 2011, timeout: float = 10.0) -> None:
            super().__init__(port, timeout)
            self._protocol.last_nak_detail = "YU"  # the !Y (restore) NAK token

        async def _send_command(self, request: Request) -> str:
            del request
            return "NAK"

    cli_panel(P2)
    r2 = CliRunner().invoke(cli.cli, ["-c", str(cfg), "set-zone-restore", "9"])  # text error
    assert r2.exit_code == 1
    assert "Error: Panel NAK (-YU): restore zone 9 (undefined)" in r2.output
