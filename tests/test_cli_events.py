import asyncio
import json
import signal
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from click.testing import CliRunner

import pydmp.cli as cli


@dataclass
class _Parsed:
    category: str
    type_code: str
    area: str
    zone: str
    device: str
    system_text: str


class _Srv:
    """Fake S3 server: invokes the callback once on start; with ``interrupt`` it then raises SIGINT."""

    interrupt = False
    instances: list["_Srv"]

    def __init__(self, host: str, port: int) -> None:
        del host, port
        self.cb: Callable[[object], object] | None = None
        self.stopped = False
        self.instances.append(self)

    def register_callback(self, cb: Callable[[object], object]) -> None:
        self.cb = cb

    async def start(self) -> None:
        if self.cb:
            self.cb(object())
        if self.interrupt:
            asyncio.get_running_loop().call_later(0.05, signal.raise_signal, signal.SIGINT)

    async def stop(self) -> None:
        self.stopped = True


async def _no_sleep(_: float) -> None:
    return None


@pytest.mark.parametrize("ending", ["duration", "sigint"])
@pytest.mark.parametrize("as_json", [False, True])
def test_cli_listen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ending: str, *, as_json: bool) -> None:
    monkeypatch.setattr(_Srv, "interrupt", ending == "sigint")
    monkeypatch.setattr(_Srv, "instances", [], raising=False)
    monkeypatch.setattr(cli.events, "DMPStatusServer", _Srv)
    monkeypatch.setattr(cli.events, "parse_s3_message", lambda _msg: _Parsed("Zc", "ON", "1", "2", "3", "OK"))
    if ending == "duration":
        monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    args = ["listen", "--duration", "1" if ending == "duration" else "0"]
    if as_json:
        args.insert(1, "--json")
    # An absent config file: never read a config.yaml in the working directory.
    res = CliRunner().invoke(cli.cli, ["-c", str(tmp_path / "absent.yaml"), *args])

    assert res.exit_code == (0 if ending == "duration" else 1)
    first, *rest = res.output.splitlines()
    assert rest == ([] if ending == "duration" else ["", "Aborted!"])
    if as_json:
        obj = json.loads(first)
        assert obj["category"] == "Zc"
        assert obj["type_code"] == "ON"
    else:
        assert "Zc" in first
        assert "ON" in first
        assert "a=1" in first
    assert _Srv.instances[0].stopped is True
