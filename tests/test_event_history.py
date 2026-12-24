"""The app's native history route, query units and response boundary."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qubopy.exceptions import QuboCommandError

from custom_components.qubo_hcp01.api import async_fetch_event_history


def camera():
    return SimpleNamespace(device_id="camera", unit_id="unit", entity_id="entity")


async def test_native_history_request_uses_device_binding_and_millisecond_dates():
    rows = [{"deviceUUID": "camera", "timestamp": 0, "services": {}}]
    client = SimpleNamespace(sp_id="sp", request=AsyncMock(return_value=rows))
    now = datetime(2026, 12, 23, 18, 30, tzinfo=timezone.utc)
    assert await async_fetch_event_history(client, camera(), now=now) is rows
    client.request.assert_awaited_once_with(
        "GET", "/control-monitor/api/v1/sp/sp/event-history",
        params={"deviceUUID": "camera", "unitUUID": "unit", "entityUUID": "entity",
                "fromDate": 1798049700000, "toDate": 1798050600000, "records": 200},
    )


@pytest.mark.parametrize("bad", [None, {}, {"events": []}, "[]", [None] * 2001])
async def test_history_rejects_unestablished_wrappers_or_oversized_results(bad):
    client = SimpleNamespace(sp_id="sp", request=AsyncMock(return_value=bad))
    with pytest.raises(ValueError, match="unsupported event-history"):
        await async_fetch_event_history(client, camera())


@pytest.mark.parametrize("missing", ["device_id", "unit_id", "entity_id"])
async def test_history_does_not_send_an_unbound_request(missing):
    client = SimpleNamespace(sp_id="sp", request=AsyncMock())
    device = camera()
    setattr(device, missing, "")
    with pytest.raises(QuboCommandError, match="binding"):
        await async_fetch_event_history(client, device)
    client.request.assert_not_awaited()
