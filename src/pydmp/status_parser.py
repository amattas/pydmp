"""Temporary re-export of :mod:`pydmp.events.parser` (removed with ``status_server``)."""

from .events.model import ParsedEvent
from .events.parser import parse_s3_message

__all__ = ["ParsedEvent", "parse_s3_message"]
