from pathlib import Path

import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from tests.fakes import CliPanel, ConfigFactory, MinimalPanel


def test_cli_help_sections() -> None:
    r = CliRunner().invoke(cli.cli, ["--help"])
    assert r.exit_code == 0
    assert "Panel Control" in r.output and "Status & Query" in r.output


def test_cli_text_arm_disarm_outputs_sensor(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    class OutputStub:
        def __init__(self, n: int) -> None:
            self.number = n
            self.name = f"Out{n}"
            self._state = "ON"

        @property
        def state(self) -> str:  # mimic Output.state
            return self._state

        def to_dict(self) -> dict[str, object]:
            return {"number": self.number, "name": self.name, "state": self._state}

    class P(MinimalPanel):
        async def arm_areas(self, areas: list[int], **kwargs: object) -> None:
            del areas, kwargs
            return None

        async def disarm_areas(self, areas: list[int]) -> None:
            del areas
            return None

        async def update_output_status(self) -> None:
            return None

        async def get_outputs(self) -> list[OutputStub]:
            return [OutputStub(1), OutputStub(2)]

        async def sensor_reset(self) -> None:
            return None

    cli_panel(P)
    cfg = cli_cfg()
    r1 = CliRunner().invoke(cli.cli, ["-c", str(cfg), "arm", "1,2"])  # text mode
    assert r1.exit_code == 0 and "Arming areas" in r1.output

    r2 = CliRunner().invoke(cli.cli, ["-c", str(cfg), "disarm", "1"])  # text mode
    assert r2.exit_code == 0 and "Disarming area" in r2.output

    r3 = CliRunner().invoke(cli.cli, ["-c", str(cfg), "get-outputs"])  # table output
    assert r3.exit_code == 0 and "Outputs" in r3.output

    r4 = CliRunner().invoke(cli.cli, ["-c", str(cfg), "sensor-reset"])  # text mode
    assert r4.exit_code == 0 and "Sensor reset" in r4.output


def test_cli_config_yaml_parse_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    # A tab-indented key line is a YAML error whose source snippet would echo the remote key.
    bad.write_text("panel:\n  host: h\n\tremote_key: SECRET12\n")
    out = CliRunner().invoke(cli.cli, ["-c", str(bad), "arm", "1"])
    assert out.exit_code != 0
    assert "Error parsing config" in out.output
    assert "SECRET12" not in out.output


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("[1, 2, 3]", "Invalid config", id="invalid-shape"),
        pytest.param(None, "Config file not found", id="missing-file"),
    ],
)
def test_cli_config_errors(tmp_path: Path, content: str | None, expected: str) -> None:
    cfg = tmp_path / "cfg.yaml"
    if content is not None:
        cfg.write_text(content)
    out = CliRunner().invoke(cli.cli, ["-c", str(cfg), "arm", "1"])
    assert out.exit_code == 1
    assert expected in out.output


def test_cli_debug_flag_executes(cli_panel: CliPanel, cli_cfg: ConfigFactory) -> None:
    class P(MinimalPanel):
        async def arm_areas(self, areas: list[int], **kwargs: object) -> None:
            del areas, kwargs
            return None

    cli_panel(P)
    cfg = cli_cfg()
    r = CliRunner().invoke(cli.cli, ["-d", "-c", str(cfg), "arm", "1"])  # debug flag
    assert r.exit_code == 0
