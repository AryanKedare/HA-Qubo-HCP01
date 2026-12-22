"""Device-scoped serialization for single-consumer Qubo cloud operations."""
from __future__ import annotations

import asyncio
from typing import Any


class StreamSessionGate:
    """Serialize start/stop and capture operations for one device."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()


def get_session_gate(device: Any) -> StreamSessionGate:
    """Get one gate shared between camera and motion capture."""
    gate = getattr(device, "_ha_session_gate", None)
    if gate is None:
        gate = StreamSessionGate()
        device._ha_session_gate = gate
    return gate
