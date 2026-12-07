"""MQTT bridge for PyDMP (``pip install pydmp[mqtt]``): panel state and Serial 3 events to an existing broker.

Core ``pydmp`` never imports this package. Importing it without the ``[mqtt]`` extra raises an
``ImportError`` that says how to install it.
"""

import importlib.util

if importlib.util.find_spec("aiomqtt") is None:
    raise ImportError(
        "The MQTT bridge needs its dependencies: pip install pydmp[mqtt]",
        name="aiomqtt",
    )
