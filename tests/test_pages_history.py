"""Event history: the window value model and the ``?EI`` page split (docs/protocol.md "Get time / event history")."""

import importlib

import pytest

from pydmp.exceptions import DMPInvalidParameterError


def test_history_window_bounds() -> None:
    # The newer bound may not exceed the older one (both minutes ago); the 0-65535 range stays on the spec.
    history = importlib.import_module("pydmp.model.history")
    with pytest.raises(DMPInvalidParameterError):
        history.HistoryWindow(older_minutes=5, newer_minutes=6)
