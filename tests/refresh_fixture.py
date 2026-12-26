"""Disable the new refresh rule in tests focused on unrelated battle behavior."""
from unittest.mock import Mock


def disabled_refresh():
    return Mock(entered=Mock(return_value=False), pending=False,
                due=Mock(return_value=False), full_started=Mock(return_value=None))
