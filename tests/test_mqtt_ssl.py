"""Regression test for the qubopy MQTT SSL initialization regression.

This uses the real pinned qubopy library but mocks Paho's network client, so
the test does not reach Qubo Cloud or require user credentials.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

import paho.mqtt.client as paho
from qubopy import QuboMqttListener
import qubopy.mqtt as qubo_mqtt


MANIFEST = Path(__file__).resolve().parents[1] / "custom_components" / "qubo_doorbell" / "manifest.json"


class FakeAuth:
    user_uuid = "test-user"

    async def get_valid_access_token(self) -> str:
        return "fake-token"


class FakePahoClient:
    """Replace network activity while exercising upstream listener.start()."""

    last_instance = None

    def __init__(self, *args, **kwargs):
        FakePahoClient.last_instance = self
        self.tls_context = None
        self.subscribed_topics = []
        self.on_connect = None

    def username_pw_set(self, *, username, password):
        self.username = username

    def tls_set_context(self, context):
        self.tls_context = context

    def subscribe(self, topic, qos=0):
        self.subscribed_topics.append(topic)

    def connect(self, *args, **kwargs):
        # qubopy executes mqttc.connect in the executor. Emulate CONNACK.
        self.on_connect(self, None, None, 0)
        return 0

    def loop_start(self):
        pass

    def disconnect(self):
        pass

    def loop_stop(self):
        pass


class MqttSslTests(unittest.IsolatedAsyncioTestCase):
    async def test_ssl_trust_store_loaded_off_event_loop(self):
        """Neither load_default_certs nor set_default_verify_paths may run on HA's loop."""
        manifest = json.loads(MANIFEST.read_text())
        self.assertIn("qubopy[mqtt]==0.3.2", manifest["requirements"])

        event_loop_thread = threading.current_thread()
        created_on = []
        trusted_context = object()

        def create_context():
            # This function models ssl.create_default_context / CA loading.
            # In HA it may perform blocking filesystem I/O.
            created_on.append(threading.current_thread())
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return trusted_context
            raise AssertionError("SSL context creation ran on the asyncio event loop")

        listener = QuboMqttListener(
            FakeAuth(), unit_uuids=["test-unit"], loop=asyncio.get_running_loop()
        )
        with (
            patch.object(paho, "Client", FakePahoClient),
            patch.object(qubo_mqtt.ssl, "create_default_context", side_effect=create_context),
        ):
            try:
                await listener.start(connect_timeout=2)
                self.assertTrue(listener.is_running)
                self.assertEqual(len(created_on), 1)
                self.assertIsNot(created_on[0], event_loop_thread)
                self.assertIs(FakePahoClient.last_instance.tls_context, trusted_context)
                self.assertEqual(
                    FakePahoClient.last_instance.subscribed_topics,
                    ["/monitor/test-unit/#"],
                )
            finally:
                await listener.stop()


if __name__ == "__main__":
    unittest.main()
