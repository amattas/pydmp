"""Output default-creation and missing area/zone KeyError paths."""

import pytest

from pydmp.panel import DMPPanel
from pydmp.protocol import StatusResponse
from pydmp.wire.spec import Request
from tests.fakes import cast_transport


async def test_get_outputs_creates_defaults_without_connection() -> None:
    p = DMPPanel()
    outs = await p.get_outputs()
    # Should create outputs 1-4 by default
    nums = [o.number for o in outs]
    assert nums[:4] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    ("getter", "number"),
    [
        pytest.param("get_output", 0, id="output-0"),
        pytest.param("get_output", 1000, id="output-1000"),
        pytest.param("get_area", 99, id="area-99"),
        pytest.param("get_zone", 99, id="zone-99"),
    ],
)
async def test_get_missing_entity_raises(monkeypatch: pytest.MonkeyPatch, getter: str, number: int) -> None:
    # Output numbers outside 1-999 are rejected; a connected panel whose status
    # refresh reports no areas or zones raises KeyError for a missing one.
    p = DMPPanel()

    class _Conn:
        is_connected = True

    p._connection = cast_transport(_Conn())

    async def empty_status(self: DMPPanel, request: Request) -> StatusResponse:
        del self, request
        return StatusResponse(areas={}, zones={})

    monkeypatch.setattr(DMPPanel, "_send_command", empty_status)
    with pytest.raises(KeyError):
        await getattr(p, getter)(number)
