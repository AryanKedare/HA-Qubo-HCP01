"""Offline tests: import this custom integration without a running HA server."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from qubopy import QuboAppStream, QuboStreamError  # noqa: E402


@pytest.fixture(autouse=True)
def app_route_offline(monkeypatch, request):
    """Keep tests off the network; app-route tests opt in with their own fakes."""
    if request.node.get_closest_marker("app_route"):
        return

    async def unavailable(self):
        raise QuboStreamError("offline_test")

    monkeypatch.setattr(QuboAppStream, "open", unavailable)
