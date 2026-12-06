"""``pydmp discover``: SDDP search from the command line, against the loopback ``FakeSddpPanel``."""

from __future__ import annotations

import importlib
import json
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp import DiscoveredPanel

if TYPE_CHECKING:
    from pathlib import Path

    from pydmp.testing import FakeSddpPanel


@pytest.mark.parametrize(
    ("extra", "exit_code"),
    [
        pytest.param([], 0, id="text"),
        pytest.param(["--json"], 0, id="json"),
        # DMPDiscoveryError has its own exit status and the CLI's JSON error shape.
        pytest.param(["--json", "--bind", "192.0.2.1"], 19, id="unbindable-bind-json"),
        # A bad --target is a usage error (exit 2), not a traceback.
        pytest.param(["--json", "--target", "127.0.0.1:70000"], 2, id="target-port-out-of-range"),
        pytest.param(["--json", "--target", "localhost"], 2, id="target-not-ipv4"),
        pytest.param(["--json", "--target", "127.0.0.1:"], 2, id="target-empty-port"),
        pytest.param(["--json", "--timeout", "nan"], 2, id="timeout-nan"),
    ],
)
def test_discover_output(fake_sddp: FakeSddpPanel, tmp_path: Path, extra: list[str], exit_code: int) -> None:
    host, port = fake_sddp.address
    # No config file and no panel session: discovery needs neither.
    argv = ["-c", str(tmp_path / "absent.yaml"), "discover", "--target", f"{host}:{port}", "--timeout", "0.2", *extra]
    result = CliRunner().invoke(cli.cli, argv)
    assert result.exit_code == exit_code, result.output
    if exit_code == 2:  # click's usage-error status
        assert {"--target": "PORT 1-65535", "--timeout": "finite number"}[extra[1]] in result.output

    elif exit_code:
        error = json.loads(result.output)
        assert error["ok"] is False
        assert "192.0.2.1" in error["error"]
    elif "--json" in extra:
        panels = json.loads(result.output)["panels"]
        assert [(p["host"], p["mac"], p["model"], p["max_age"]) for p in panels] == [
            ("127.0.0.1", "000b9402c5a9", "XR150", 90)
        ]
    else:
        assert ["127.0.0.1", "000b9402c5a9", "XR150", "dmp:security:XR150", "90"] in [
            line.replace("│", " ").split() for line in result.output.splitlines()
        ]


def test_discover_renders_type_literally(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Type comes from an unauthenticated datagram: Rich markup in it is text, never markup or a link.
    panel = DiscoveredPanel(
        host="10.0.0.5", mac="000b9402c5a9", model="XR150", sddp_type="dmp:security:[/b]", max_age=90, last_seen=0.0
    )

    async def found(**_: object) -> list[DiscoveredPanel]:
        return [panel]

    monkeypatch.setattr(importlib.import_module("pydmp.cli.discover"), "discover", found)
    result = CliRunner().invoke(cli.cli, ["-c", str(tmp_path / "absent.yaml"), "discover"])
    assert result.exit_code == 0, result.output
    assert "dmp:security:[/b]" in result.output
