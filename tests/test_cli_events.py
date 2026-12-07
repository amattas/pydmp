import asyncio
import json
import signal
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp import ParsedEvent, parse_s3_message
from pydmp.events.frame import message_from_body
from pydmp.testing.s3 import s3_body

# Realtime events: a Zc output-on event re-sent 3 minutes late (a replay). Frames are not authenticated, so its
# area field carries Rich markup and an ESC byte: the text output must print both inertly.
EVENT = parse_s3_message(
    message_from_body(
        "    1", s3_body("Zc", 't "ON', 'v 002"OUT2', 'a [link=x]1\x1b"MAIN', 'z 003"HALL'), minutes_ago=3
    )
)


class _Srv:
    """Fake S3 server: delivers ``EVENT`` to the subscriber on start; with ``interrupt`` it then raises SIGINT."""

    interrupt = False
    instances: list["_Srv"]

    def __init__(self, host: str, port: int) -> None:
        del host, port
        self.cb: Callable[[ParsedEvent], object] | None = None
        self.stopped = False
        self.instances.append(self)

    def subscribe(self, cb: Callable[[ParsedEvent], object]) -> Callable[[], None]:
        self.cb = cb
        return lambda: None

    async def start(self) -> None:
        if self.cb:
            self.cb(EVENT)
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
        assert (obj["category"], obj["type_code"], obj["device_name"]) == ("Zc", "ON", "OUT2")
        assert (obj["minutes_ago"], obj["is_replay"], obj["zone_number"]) == (3, True, 3)
    else:
        assert first.split() == ["Zc", "ON", "a=[link=x]1\\x1b", "z=003", "v=002", "(replay,", "3", "min", "ago)"]
    assert _Srv.instances[0].stopped is True
