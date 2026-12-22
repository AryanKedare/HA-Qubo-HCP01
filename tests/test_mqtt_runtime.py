"""Tests for MQTT startup supervision without Home Assistant dependencies."""
from __future__ import annotations

import asyncio
import importlib.util
import logging
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock


SOURCE = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "qubo_doorbell"
    / "mqtt_runtime.py"
)
spec = importlib.util.spec_from_file_location("qubo_test_mqtt_runtime", SOURCE)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_connected_listener_sets_online_without_retry(self):
        listener = Mock(
            start=AsyncMock(),
            wait_subscribed=AsyncMock(return_value=True),
            stop=AsyncMock(),
        )
        status = Mock()
        logger = Mock(spec=logging.Logger)

        await runtime.async_connect_mqtt(
            listener, set_connected=status, logger=logger, retry_delay=0
        )

        listener.start.assert_awaited_once()
        listener.wait_subscribed.assert_awaited_once()
        listener.stop.assert_not_awaited()
        status.assert_called_once_with(True)
        logger.warning.assert_not_called()

    async def test_initial_connection_failure_recovers_and_hides_secrets(self):
        listener = Mock(
            start=AsyncMock(side_effect=[RuntimeError("secret-token"), None]),
            wait_subscribed=AsyncMock(return_value=True),
            stop=AsyncMock(),
        )
        status = Mock()
        logger = Mock(spec=logging.Logger)

        await runtime.async_connect_mqtt(
            listener, set_connected=status, logger=logger, retry_delay=0
        )

        self.assertEqual(listener.start.await_count, 2)
        listener.stop.assert_awaited_once()
        self.assertEqual(status.call_args_list, [
            unittest.mock.call(False), unittest.mock.call(True)
        ])
        self.assertNotIn("secret-token", str(logger.warning.call_args_list))

    async def test_missing_subscription_confirmation_retries(self):
        listener = Mock(
            start=AsyncMock(),
            wait_subscribed=AsyncMock(side_effect=[False, True]),
            stop=AsyncMock(),
        )
        status = Mock()
        logger = Mock(spec=logging.Logger)

        await runtime.async_connect_mqtt(
            listener, set_connected=status, logger=logger, retry_delay=0
        )
        self.assertEqual(listener.start.await_count, 2)
        listener.stop.assert_awaited_once()
        status.assert_any_call(False)
        status.assert_any_call(True)

    async def test_hanging_connect_times_out_without_blocking_event_loop(self):
        stop_test = asyncio.Event()
        async def never_connect(*args, **kwargs):
            await stop_test.wait()

        listener = Mock(
            start=AsyncMock(side_effect=never_connect),
            wait_subscribed=AsyncMock(return_value=True),
            stop=AsyncMock(),
        )
        status = Mock()
        logger = Mock(spec=logging.Logger)

        def stop_after_warning(*args, **kwargs):
            stop_test.set()
            raise asyncio.CancelledError
        logger.warning.side_effect = stop_after_warning

        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(
                runtime.async_connect_mqtt(
                    listener,
                    set_connected=status,
                    logger=logger,
                    start_timeout=0.01,
                    retry_delay=0,
                ),
                1,
            )
        status.assert_called_with(False)

    async def test_cancel_during_connect_propagates(self):
        async def slow_connect(*args, **kwargs):
            await asyncio.sleep(10)

        listener = Mock(
            start=AsyncMock(side_effect=slow_connect),
            wait_subscribed=AsyncMock(return_value=True),
            stop=AsyncMock(),
        )
        status = Mock()
        logger = Mock(spec=logging.Logger)
        task = asyncio.create_task(
            runtime.async_connect_mqtt(
                listener, set_connected=status, logger=logger, start_timeout=20
            )
        )
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        logger.warning.assert_not_called()


if __name__ == "__main__":
    unittest.main()
