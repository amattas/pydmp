"""The ``program`` verbs: zones, areas, outputs, devices, output groups, key fobs, holidays, output options."""

import json

import pytest
from click.testing import CliRunner

import pydmp.cli as cli
from pydmp.model.output_options import OutputAssignments, OutputOptions
from pydmp.model.programming import (
    AreaProgramming,
    BadZones,
    DeviceProgramming,
    DualAuthority,
    Holiday,
    KeyFob,
    KeyFobButton,
    OutputGroup,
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
_GROUP = OutputGroup(number=5, outputs=("001", "D02"), name="LIGHTS")
_BUTTON = KeyFobButton(
    position="top",
    action="01",
    areas=(1,),
    press_time="0",
    output="001",
    output_action="S",
)
_FOB = KeyFob(
    number=401,
    user_number=12,
    serial="05012345",
    supervision="1",
    button_count=1,
    buttons=(_BUTTON,),
)
_HOLIDAY = Holiday(number=3, holiday_class="B", month=7, day=4)
_OPTIONS = OutputOptions(
    cutoff_outputs=(1, 2),
    cutoff_minutes=15,
    heat_saver_temperature=68,
    cool_saver_temperature=None,
    assignments=OutputAssignments(comm_fail="G03"),
)

type _Record = (
    ZoneProgramming | AreaProgramming | OutputProgramming | DeviceProgramming | OutputGroup | KeyFob | Holiday
) | OutputOptions

# A value each verb's text table shows.
_SHOWN = {
    "zones": "FRONT",
    "areas": "SHOP",
    "outputs": "SIREN",
    "devices": "LOBBY",
    "output-groups": "001,D02",
    "key-fobs": "05012345",
    "holidays": "07-04",
    "output-options": "G03",
}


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

    async def get_output_groups(self) -> ProgrammingScan[OutputGroup]:
        return ProgrammingScan(records=(_GROUP,), skipped=5)

    async def get_key_fobs(self) -> ProgrammingScan[KeyFob]:
        return ProgrammingScan(records=(_FOB,), skipped=6)

    async def get_holidays(self) -> ProgrammingScan[Holiday]:
        return ProgrammingScan(records=(_HOLIDAY,), skipped=7)

    async def get_output_options(self) -> OutputOptions:
        return _OPTIONS


@pytest.mark.parametrize(
    ("verb", "record", "skipped", "global_args"),
    [
        pytest.param("zones", _ZONE, 1, (), id="zones"),
        # The area account number identifies the panel: left out unless --show-secrets.
        pytest.param("areas", _AREA, 2, (), id="areas"),
        pytest.param("areas", _AREA, 2, ("--show-secrets",), id="areas-show-secrets"),
        pytest.param("outputs", _OUTPUT, 3, (), id="outputs"),
        pytest.param("devices", _DEVICE, 4, (), id="devices"),
        pytest.param("output-groups", _GROUP, 5, (), id="output-groups"),
        pytest.param("key-fobs", _FOB, 6, (), id="key-fobs"),
        pytest.param("holidays", _HOLIDAY, 7, (), id="holidays"),
        # One record, not a scan: no skipped count.
        pytest.param("output-options", _OPTIONS, None, (), id="output-options"),
    ],
)
def test_cli_program(
    cli_panel: CliPanel,
    cli_cfg: ConfigFactory,
    *,
    verb: str,
    record: _Record,
    skipped: int | None,
    global_args: tuple[str, ...],
) -> None:
    cli_panel(_ProgramPanel)
    args = ["-c", str(cli_cfg()), *global_args, "program", verb]
    res = CliRunner().invoke(cli.cli, [*args, "--json"])
    assert res.exit_code == 0
    row = record.to_dict(include_secrets=bool(global_args))
    key = verb.replace("-", "_")
    assert json.loads(res.output) == (
        {"ok": True, key: row} if skipped is None else {"ok": True, key: [row], "skipped": skipped}
    )
    assert (_ACCOUNT in res.output) == bool(global_args)
    text = CliRunner().invoke(cli.cli, args, env={"COLUMNS": "200"})
    assert text.exit_code == 0
    assert _SHOWN[verb] in text.output
    assert skipped is None or f"skipped {skipped} malformed rows" in text.output
