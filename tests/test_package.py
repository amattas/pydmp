"""Package import smoke test (seed-once; the developer owns and extends this file)."""

import logging
import subprocess
import sys

import pytest

import pydmp

_MQTT_MODULES = (
    "[name for name in sys.modules if name.partition('.')[0] in ('aiomqtt', 'paho')]"
)


def test_package_imports() -> None:
    assert pydmp.__name__ == "pydmp"
    assert (
        sum(
            isinstance(h, logging.NullHandler)
            for h in logging.getLogger("pydmp").handlers
        )
        == 1
    )


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        # The core package and the CLI never pull in the MQTT client (pydmp[mqtt] is an optional extra).
        pytest.param(
            f"import sys, pydmp, pydmp.cli\nprint({_MQTT_MODULES})",
            "[]",
            id="core-and-cli-mqtt-free",
        ),
        # Without aiomqtt, importing the bridge says how to install it.
        pytest.param(
            "import sys\nsys.modules['aiomqtt'] = None\n"
            "try:\n    import pydmp.mqtt\nexcept ImportError as exc:\n    print(exc)",
            "pip install pydmp[mqtt]",
            id="mqtt-guard-hint",
        ),
    ],
)
def test_core_import_is_mqtt_free(script: str, expected: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )  # noqa: S603
    assert expected in result.stdout
