"""Output default-creation and missing area/zone KeyError paths."""

import pytest

from pydmp.panel import DMPPanel
from pydmp.testing import Scenario


async def test_get_outputs_creates_defaults_without_connection() -> None:
    p = DMPPanel()
    outs = await p.get_outputs()
    # Should create outputs 1-4 by default
    nums = [o.number for o in outs]
    assert nums[:4] == [1, 2, 3, 4]


@pytest.mark.parametrize("fake_panel", [Scenario(areas=(), zones=())], indirect=True)
@pytest.mark.parametrize(
    ("getter", "number"),
    [
        pytest.param("get_output", 0, id="output-0"),
        pytest.param("get_output", 1000, id="output-1000"),
        pytest.param("get_area", 99, id="area-99"),
        pytest.param("get_zone", 99, id="zone-99"),
    ],
)
async def test_get_missing_entity_raises(connected_panel: DMPPanel, getter: str, number: int) -> None:
    # Output numbers outside 1-999 are rejected; a connected panel whose status
    # refresh reports no areas or zones raises KeyError for a missing one.
    with pytest.raises(KeyError):
        await getattr(connected_panel, getter)(number)
