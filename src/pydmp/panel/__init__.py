"""``DMPPanel``: the async panel controller, assembled from its mixins."""

from .control import ControlMixin
from .events import EventsMixin
from .status import StatusMixin
from .users import UsersMixin


class DMPPanel(StatusMixin, ControlMixin, UsersMixin, EventsMixin):
    """High-level async interface to a DMP panel."""


__all__ = ["DMPPanel"]
