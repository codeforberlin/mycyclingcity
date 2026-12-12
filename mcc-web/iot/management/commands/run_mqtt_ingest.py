# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import signal
import sys
import time

import paho.mqtt.client as mqtt
from django.conf import settings
from django.core.management.base import BaseCommand

from config.logger_utils import get_logger
from iot.mqtt.ingest import MqttIngestHandler
from iot.mqtt.status_store import touch_ingest_heartbeat
from iot.mqtt.topics import ingest_subscriptions, topic_prefix

logger = get_logger("mqtt_ingest")


class Command(BaseCommand):
    help = "Subscribe to Mosquitto and route distance/motion into Django services."

    def handle(self, *args, **options):
        handler = MqttIngestHandler()
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="mcc-mqtt-ingest",
        )
        user = settings.MQTT_INGEST_USERNAME
        password = settings.MQTT_INGEST_PASSWORD or settings.MQTT_PUBLISH_PASSWORD
        if user and password:
            client.username_pw_set(user, password)

        def on_connect(_client, _userdata, _flags, reason_code, _properties=None):
            if reason_code != 0:
                logger.error("[mqtt_ingest] connect failed rc=%s", reason_code)
                return
            for pattern in ingest_subscriptions():
                client.subscribe(pattern, qos=1)
            logger.info(
                "[mqtt_ingest] subscribed %s (prefix=%s)",
                ingest_subscriptions(),
                topic_prefix(),
            )
            touch_ingest_heartbeat(subscribed_prefix=topic_prefix())

        def on_message(_client, _userdata, msg):
            try:
                handler.handle_message(msg.topic, msg.payload)
            except Exception:
                logger.exception("[mqtt_ingest] handle_message failed topic=%s", msg.topic)

        client.on_connect = on_connect
        client.on_message = on_message

        host = settings.MQTT_BROKER_HOST
        port = int(settings.MQTT_BROKER_PORT)
        logger.info("[mqtt_ingest] connecting to %s:%s", host, port)
        client.connect(host, port, keepalive=60)
        client.loop_start()

        def shutdown(_signum, _frame):
            client.loop_stop()
            client.disconnect()
            sys.exit(0)

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)

        while True:
            touch_ingest_heartbeat(subscribed_prefix=topic_prefix())
            time.sleep(1)