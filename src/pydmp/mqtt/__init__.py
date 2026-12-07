"""MQTT bridge for PyDMP (``pip install pydmp[mqtt]``): panel state and Serial 3 events to an existing broker.

Core ``pydmp`` never imports this package. Importing it without the ``[mqtt]`` extra raises an
``ImportError`` that says how to install it.
"""

import importlib.util

if importlib.util.find_spec("aiomqtt") is None:
    raise ImportError("The MQTT bridge needs its dependencies: pip install pydmp[mqtt]", name="aiomqtt")

# After the guard: these import aiomqtt.
from .bridge import MqttBridge
from .client import BrokerClient, BrokerConnectionError, BrokerFactory, BrokerSettings, Will
from .config import MqttConfig, load_bridge_config

__all__ = [
    "BrokerClient",
    "BrokerConnectionError",
    "BrokerFactory",
    "BrokerSettings",
    "MqttBridge",
    "MqttConfig",
    "Will",
    "load_bridge_config",
]
