"""Package logger for pydmp.

Importing this module attaches one ``logging.NullHandler`` to the ``pydmp`` logger, so a library user
who configures no logging sees no "no handlers could be found" output. Module loggers stay
``logging.getLogger(__name__)`` and propagate to it.
"""

import logging
from typing import Final

PACKAGE_LOGGER: Final[logging.Logger] = logging.getLogger("pydmp")
PACKAGE_LOGGER.addHandler(logging.NullHandler())
