/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#ifndef MQTT_TRANSPORT_H
#define MQTT_TRANSPORT_H

#include <Arduino.h>
#include <ArduinoJson.h>

extern String distanceUplinkTransport;
extern String velosDownlinkTransport;
extern bool gameRealtimeEnabled;
/** When false, skip OLED steering chevrons (reduces shared I2C load). */
extern bool oledSteeringChevronsEnabled;
extern String mqttBrokerHost;
extern uint16_t mqttBrokerPort;
/** When true, connect with WiFiClientSecure (MQTTS). */
extern bool mqttUseTls;
extern String mqttUsername;
extern String mqttPassword;
extern String mqttTopicDistance;
extern String mqttTopicDistanceAck;
extern String mqttTopicVelos;
extern String mqttTopicMotion;
extern String mqttTopicLatencyPing;
extern String mqttTopicLatencyPong;
extern String gameSessionId;
extern uint32_t mqttDistanceSeq;

void applyMqttConfigFromServer(JsonObject config);
void loadMqttSettingsFromNvs();
bool mqttTransportWanted();
bool mqttEnsureConnected();
void mqttLoop();
int publishDistanceMqtt(const String& jsonPayload, bool debugEnabled);
/**
 * Publish live motion. Steer path ~25–40 Hz (change-gated); speed telemetry ~5–10 Hz.
 * Optional steerNorm ∈ [-1,1] is published as steer_norm when finite.
 */
void publishMotionTelemetry(
    float speedKmh,
    float steeringDeg,
    bool debugEnabled,
    float steerNorm = NAN);
bool distanceUplinkUsesMqtt();
bool velosDownlinkUsesMqtt();
bool mqttIsConnected();
/** Disable WiFi modem sleep when game realtime needs low RTT. */
void mqttApplyWifiPowerSave();

#endif
