"""Package import smoke test (seed-once; the developer owns and extends this file)."""

import logging

import pydmp


def test_package_imports() -> None:
    assert pydmp.__name__ == "pydmp"
    assert (
        sum(
            isinstance(h, logging.NullHandler)
            for h in logging.getLogger("pydmp").handlers
        )
        == 1
    )
