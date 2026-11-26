"""Local test setup for the Raumheizung integration tests."""

import sys
from pathlib import Path

# Home Assistant finds custom integrations through the "custom_components"
# package, so the repository root has to be importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if sys.platform == "win32":
    import pytest_socket

    # On Windows the asyncio event loop itself needs a loopback socket pair,
    # which pytest-homeassistant's socket blocker refuses.
    pytest_socket.disable_socket = lambda *args, **kwargs: None
    pytest_socket.socket_allow_hosts = lambda *args, **kwargs: None

# pytest-homeassistant ships its own (empty) custom_components package for its
# testing config; make sure ours is searched first.
import custom_components  # noqa: E402

_OURS = str(Path(__file__).resolve().parents[1] / "custom_components")
if _OURS not in list(custom_components.__path__):
    custom_components.__path__.insert(0, _OURS)
