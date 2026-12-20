"""tinyhttp 1.1: a stand-in HTTP library (it never touches the network)."""

from tinyhttp.client import Session, get

__all__ = ["Session", "get"]
