"""Missing output, area and zone lookups."""

import pytest

from pydmp.exceptions import DMPInvalidParameterError
from pydmp.panel import DMPPanel
from pydmp.testing import Scenario


@pytest.mark.parametrize("fake_panel", [Scenario(areas=(), zones=())], indirect=True)
@pytest.mark.parametrize(
    ("getter", "number", "error"),
    [
        pytest.param("get_output", 0, DMPInvalidParameterError, id="output-0"),
        pytest.param("get_output", 1000, DMPInvalidParameterError, id="output-1000"),
        pytest.param("get_area", 99, KeyError, id="area-99"),
        pytest.param("get_zone", 99, KeyError, id="zone-99"),
    ],
)
async def test_get_missing_entity_raises(
    connected_panel: DMPPanel, getter: str, number: int, error: type[Exception]
) -> None:
    # Output selectors outside 1-999 are invalid (Outputs !Q); a connected panel whose status
    # refresh reports no areas or zones raises KeyError for a missing one.
    with pytest.raises(error):
        await getattr(connected_panel, getter)(number)
