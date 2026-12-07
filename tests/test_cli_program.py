"""The ``program`` verbs: zones, areas, outputs and devices (programming pages, read-only)."""

import json

import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp.model.programming import (
    AreaProgramming,
    BadZones,
    DeviceProgramming,
    DualAuthority,
    OutputProgramming,
    ProgrammingScan,
    ZoneProgramming,
    ZoneType,
)
from tests.fakes import CliPanel, ConfigFactory, MinimalPanel

_ACCOUNT = "54321"
_ZONE = ZoneProgramming(
    number=7,
    name="FRONT",
    zone_type=ZoneType.EXIT,
    area=1,
    armed_areas=(),
    wireless=False,
    wireless_serial="--------",
    fields={"type": "EX"},
)
_AREA = AreaProgramming(
    number=2,
    name="SHOP",
    account=_ACCOUNT,
    bad_zones=BadZones.FORCE,
    dual_authority=DualAuthority.NO,
    late_arm_delay=60,
    fields={"acct_num": _ACCOUNT, "bad_zn": "F"},
)
_OUTPUT = OutputProgramming(number=3, name="SIREN", serial="01234567", fields={"rt_stat": "Y"})
_DEVICE = DeviceProgramming(
    number=4,
    name="LOBBY",
    access_areas=(1, 2),
    egress_areas=(),
    serial="--------",
    fields={"type": "1"},
)


class _ProgramPanel(MinimalPanel):
    async def get_zone_programming(self, *, zone: int | None = None) -> ProgrammingScan[ZoneProgramming]:
        assert zone is None
        return ProgrammingScan(records=(_ZONE,), skipped=1)

    async def get_area_programming(self) -> ProgrammingScan[AreaProgramming]:
        return ProgrammingScan(records=(_AREA,), skipped=2)

    async def get_output_programming(self) -> ProgrammingScan[OutputProgramming]:
        return ProgrammingScan(records=(_OUTPUT,), skipped=3)

    async def get_device_programming(self) -> ProgrammingScan[DeviceProgramming]:
        return ProgrammingScan(records=(_DEVICE,), skipped=4)


@pytest.mark.parametrize(
    ("verb", "record", "skipped", "global_args"),
    [
        pytest.param("zones", _ZONE, 1, (), id="zones"),
        # The area account number identifies the panel: left out unless --show-secrets.
        pytest.param("areas", _AREA, 2, (), id="areas"),
        pytest.param("areas", _AREA, 2, ("--show-secrets",), id="areas-show-secrets"),
        pytest.param("outputs", _OUTPUT, 3, (), id="outputs"),
        pytest.param("devices", _DEVICE, 4, (), id="devices"),
    ],
)
def test_cli_program(
    cli_panel: CliPanel,
    cli_cfg: ConfigFactory,
    *,
    verb: str,
    record: ZoneProgramming | AreaProgramming | OutputProgramming | DeviceProgramming,
    skipped: int,
    global_args: tuple[str, ...],
) -> None:
    cli_panel(_ProgramPanel)
    args = ["-c", str(cli_cfg()), *global_args, "program", verb]
    res = CliRunner().invoke(cli.cli, [*args, "--json"])
    assert res.exit_code == 0
    assert json.loads(res.output) == {
        "ok": True,
        verb: [record.to_dict(include_secrets=bool(global_args))],
        "skipped": skipped,
    }
    assert (_ACCOUNT in res.output) == bool(global_args)
    text = CliRunner().invoke(cli.cli, args, env={"COLUMNS": "200"})
    assert text.exit_code == 0
    assert record.name in text.output
    assert f"skipped {skipped} malformed rows" in text.output
