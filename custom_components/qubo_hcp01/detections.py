"""Authenticated live detections with REST history as a separate fallback.

Only qubopy's normal TLS monitor subscriptions are used. No control topics,
payload logging, discovery of other units, or media session data is needed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import logging
import re
from typing import Any

from qubopy import QuboClient, QuboMqttEvent, QuboMqttListener
from qubopy.exceptions import QuboAuthError, QuboConnectionError

from .state import Detection, DetectionTracker, parse_mqtt_detection

_LOGGER = logging.getLogger(__name__)
_FRESHNESS = timedelta(minutes=5)
_MAX_FUTURE_SKEW = timedelta(minutes=2)
_RETRY_INITIAL = 5


def _protocol_label(value: Any) -> str:
    """Export bounded protocol labels, never arbitrary payload values."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", value):
        return value
    return "other"


class QuboDetectionListener:
    """Keep one renewable monitor connection for the selected camera units.

    ``async_start`` schedules a supervised background connection and returns
    immediately. A temporary broker failure cannot block integration setup.
    ``on_update`` is called with an empty tuple when availability changes.
    The owner must close this listener before closing its QuboClient.
    """

    def __init__(
        self,
        client: QuboClient,
        device_units: Mapping[str, str],
        trackers: dict[str, DetectionTracker],
        on_update: Callable[[str, tuple[Detection, ...]], None],
        on_auth_failure: Callable[[], Awaitable[None] | None],
    ) -> None:
        self._client = client
        self._device_units = {key: unit for key, unit in device_units.items() if unit}
        self._trackers = trackers
        self._on_update = on_update
        self._on_auth_failure = on_auth_failure
        self._listener: QuboMqttListener | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._auth_failed = False
        self._status = "not_started"
        self._accept_after = datetime.now(timezone.utc)
        self.last_event_status = "waiting"
        self.events_received = 0
        self.last_detection_clock_offset_seconds: float | None = None
        self.monitor_events_received = 0
        self.selected_camera_events_received = 0
        self.ignored_unit_events = 0
        self.ignored_device_events = 0
        self._service_counts: dict[str, int] = {}
        self._last_selected_event: dict[str, Any] | None = None

    def diagnostic_data(self) -> dict[str, Any]:
        """Summarize monitor routing without IDs, parameter values or raw data."""
        return {
            "monitor_events_received": self.monitor_events_received,
            "selected_camera_events_received": self.selected_camera_events_received,
            "ignored_unit_events": self.ignored_unit_events,
            "ignored_device_events": self.ignored_device_events,
            "services": dict(self._service_counts),
            "last_detection_clock_offset_seconds": self.last_detection_clock_offset_seconds,
            "last_selected_event": (
                {**self._last_selected_event, "parameter_keys": list(self._last_selected_event["parameter_keys"])}
                if self._last_selected_event is not None else None
            ),
        }

    @property
    def available(self) -> bool:
        """Require SUBACK, rather than a merely open socket, for live events."""
        return bool(
            not self._closed
            and not self._auth_failed
            and self._listener is not None
            and self._listener.subscribed
        )

    @property
    def status(self) -> str:
        """Return a fixed diagnostic label without cloud response details."""
        if self._closed:
            return "stopped"
        if self._auth_failed:
            return "authentication_required"
        if self.available:
            return "connected"
        if self._listener is not None and self._listener.is_running:
            return "reconnecting"
        return self._status

    async def async_start(self) -> None:
        """Start once; setup never waits for a remote MQTT connection."""
        if self._closed or self._task is not None:
            return
        if not self._device_units:
            self._status = "no_unit"
            return
        self._accept_after = datetime.now(timezone.utc)
        self._status = "connecting"
        self._task = asyncio.create_task(self._async_run(), name="Qubo live detections")

    async def async_close(self) -> None:
        """Cancel retries and close the MQTT socket on unload, even mid-connect."""
        if self._closed:
            return
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._status = "stopped"

    async def _async_run(self) -> None:
        delay = _RETRY_INITIAL
        while not self._closed and not self._auth_failed:
            self._status = "connecting"
            listener = self._listener = QuboMqttListener(
                self._client,
                unit_uuids=sorted(set(self._device_units.values())),
                on_auth_failure=self._async_auth_failure,
            )
            unsubscribe = listener.add_event_listener(self._handle_event)
            try:
                async with asyncio.timeout(25):
                    # Preserve the library's verified TLS/authentication defaults.
                    await listener.start(connect_timeout=15)
                    if not await listener.wait_subscribed(timeout=5):
                        raise QuboConnectionError("Monitor subscription was not acknowledged")
                delay = _RETRY_INITIAL
                self._status = "connected"
                self._notify_availability()
                previous = True
                disconnected_at: float | None = None
                loop = asyncio.get_running_loop()
                while not self._closed and not self._auth_failed and listener.is_running:
                    await asyncio.sleep(5)
                    current = self.available
                    if current != previous:
                        self._notify_availability()
                        previous = current
                    if current:
                        disconnected_at = None
                    elif disconnected_at is None:
                        disconnected_at = loop.time()
                    elif loop.time() - disconnected_at > 60:
                        # The library normally reconnects automatically. Replace
                        # a socket whose new subscriptions never recover.
                        raise QuboConnectionError("Monitor subscription did not recover")
            except QuboAuthError:
                await self._async_auth_failure()
            except asyncio.CancelledError:
                raise
            except (ImportError, OSError, TimeoutError, QuboConnectionError, ValueError) as err:
                self._status = "unavailable"
                # Exception text can contain account/server details; export only
                # its class. Polling remains usable while this connection retries.
                _LOGGER.warning("Live Qubo detections unavailable (%s); retrying", type(err).__name__)
                if isinstance(err, ImportError):
                    self._status = "dependency_missing"
                    return
            finally:
                unsubscribe()
                self._listener = None
                try:
                    async with asyncio.timeout(10):
                        await listener.stop()
                except (OSError, TimeoutError):
                    _LOGGER.warning("Timed out closing the Qubo detection connection")
                if not self._closed:
                    self._notify_availability()
            if not self._closed and not self._auth_failed:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    async def _async_auth_failure(self) -> None:
        if self._closed or self._auth_failed:
            return
        self._auth_failed = True
        self._status = "authentication_required"
        self._notify_availability()
        result = self._on_auth_failure()
        if inspect.isawaitable(result):
            await result

    def _notify_availability(self) -> None:
        for device_id in self._device_units:
            self._on_update(device_id, ())

    def _handle_event(self, event: QuboMqttEvent) -> None:
        """Accept only new, timestamped detections from the selected unit/device."""
        if self._closed or self._auth_failed:
            return
        if not isinstance(event.topic, str) or event.topic.strip("/").split("/", 1)[0] != "monitor":
            return
        self.monitor_events_received += 1
        if event.unit_uuid not in self._device_units.values():
            self.ignored_unit_events += 1
            return
        unit = self._device_units.get(event.device_uuid)
        if unit is None:
            self.ignored_device_events += 1
            return
        if event.unit_uuid != unit:
            self.ignored_unit_events += 1
            return
        self.selected_camera_events_received += 1
        label = _protocol_label(event.service)
        if label not in self._service_counts and len(self._service_counts) >= 16:
            label = "other_services"
        self._service_counts[label] = self._service_counts.get(label, 0) + 1
        params = event.parameters if isinstance(event.parameters, dict) else {}
        raw = event.raw_payload if isinstance(event.raw_payload, dict) else {}
        self._last_selected_event = {
            "service": _protocol_label(event.service),
            "event_name": _protocol_label(event.event_name),
            "parameter_keys": sorted({_protocol_label(key) for key in params})[:16],
            "has_event_timestamp": event.timestamp is not None,
            "has_payload_timestamp": raw.get("timestamp") is not None,
            "has_parameter_timestamp": params.get("timestamp") is not None,
        }
        if event.service != "recordingControl":
            return
        self.events_received += 1
        detection = parse_mqtt_detection(event, event.device_uuid)
        if detection is None:
            self.last_event_status = "unsupported_or_missing_timestamp"
            self.last_detection_clock_offset_seconds = None
            return
        now = datetime.now(timezone.utc)
        self.last_detection_clock_offset_seconds = round((detection.reported_at - now).total_seconds(), 3)
        if detection.reported_at <= self._accept_after or now - detection.reported_at > _FRESHNESS:
            self.last_event_status = "history_ignored"
            return
        if detection.reported_at > now:
            if detection.reported_at - now > _MAX_FUTURE_SKEW:
                self.last_event_status = "future_timestamp_ignored"
                return
            # A small camera/broker clock lead must not discard a live alert.
            # Normalize delivery time while retaining the original identity for
            # duplicate suppression across MQTT and later REST history.
            detection = replace(detection, reported_at=now)
        events = self._trackers[event.device_uuid].consume_live(detection)
        self.last_event_status = (
            "received_clock_adjusted" if self.last_detection_clock_offset_seconds > 0 else "received"
        ) if events else "duplicate_ignored"
        if events:
            self._on_update(event.device_uuid, events)
