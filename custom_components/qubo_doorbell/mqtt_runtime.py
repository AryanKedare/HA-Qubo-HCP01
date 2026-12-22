"""Non-blocking Qubo MQTT connection supervisor.

MQTT is required for ring/motion notifications, but not for authenticated
camera entities or visitor snapshots. A broker outage must never keep the
Home Assistant config entry in the 'setting up' state indefinitely.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import Any

MQTT_START_TIMEOUT = 30.0
MQTT_SUBSCRIBE_TIMEOUT = 7.0
MQTT_STOP_TIMEOUT = 10.0
MQTT_RETRY_DELAY = 60.0


async def async_connect_mqtt(
    listener: Any,
    *,
    set_connected: Callable[[bool], None],
    logger: logging.Logger,
    start_timeout: float = MQTT_START_TIMEOUT,
    subscribe_timeout: float = MQTT_SUBSCRIBE_TIMEOUT,
    retry_delay: float = MQTT_RETRY_DELAY,
) -> None:
    """Connect/retry MQTT independently of Home Assistant entry setup.

    The upstream qubopy listener has internal automatic reconnection after
    a successful connection. Only initial connection needs this retry loop.
    """
    while True:
        try:
            async with asyncio.timeout(start_timeout):
                await listener.start(connect_timeout=min(15.0, start_timeout))
                if not await listener.wait_subscribed(timeout=subscribe_timeout):
                    raise TimeoutError("Qubo MQTT subscription not acknowledged")
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            set_connected(False)
            # Do not log arbitrary exception text: Qubo exceptions can embed
            # credentials, access tokens, or signed URLs.
            logger.warning(
                "Qubo MQTT connection failed (%s); will retry in %ds. "
                "Camera access remains available; ring/motion events are offline.",
                type(err).__name__,
                retry_delay,
            )
            try:
                async with asyncio.timeout(MQTT_STOP_TIMEOUT):
                    await listener.stop()
            except asyncio.CancelledError:
                raise
            except Exception as stop_err:  # noqa: BLE001
                logger.warning(
                    "Qubo MQTT cleanup failed (%s)",
                    type(stop_err).__name__,
                )
            await asyncio.sleep(retry_delay)
        else:
            set_connected(True)
            logger.info("Qubo MQTT connected and subscribed to real-time events")
            return
