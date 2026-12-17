/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "mqtt_transport.h"
#include "device_management.h"
#include <PubSubClient.h>
#include <WiFi.h>
#include <Preferences.h>
#include <ArduinoJson.h>
#include <math.h>

String distanceUplinkTransport = "http";
String velosDownlinkTransport = "http";
bool gameRealtimeEnabled = false;
bool oledSteeringChevronsEnabled = false; // OLED angle chevrons removed (perf); flag ignored for draw
String mqttBrokerHost = "";
uint16_t mqttBrokerPort = 1883;
String mqttUsername = "";
String mqttPassword = "";
String mqttTopicDistance = "";
String mqttTopicDistanceAck = "";
String mqttTopicVelos = "";
String mqttTopicMotion = "";
String mqttTopicLatencyPing = "";
String mqttTopicLatencyPong = "";
String gameSessionId = "";
uint32_t mqttDistanceSeq = 0;
static uint32_t mqttMotionSeq = 0;
static uint32_t mqttBootId = 0;

static WiFiClient mqttWifiClient;
static PubSubClient mqttClient(mqttWifiClient);
static unsigned long lastMotionPublishMs = 0;
// Live motion: ~25 Hz while moving; idle heartbeat slower (QoS 0 / non-retained publish).
static const unsigned long MOTION_INTERVAL_MS = 40;
static const unsigned long MOTION_IDLE_INTERVAL_MS = 250;
static const float MOTION_IDLE_SPEED_MPS = 0.05f;
static const float MOTION_IDLE_STEER_DEG = 2.0f;
// PubSubClient: do not publish from inside onMqttMessage — defer to mqttLoop.
static bool latencyPongPending = false;
static String latencyPongPayload = "";

extern bool debugEnabled;

/** Derive latency topics from motion/distance base if NVS/config not yet filled. */
static void ensureLatencyTopics() {
  if (mqttTopicLatencyPing.length() > 0 && mqttTopicLatencyPong.length() > 0) {
    return;
  }
  String base = "";
  if (mqttTopicMotion.length() > 0) {
    const int idx = mqttTopicMotion.lastIndexOf('/');
    if (idx > 0) {
      base = mqttTopicMotion.substring(0, idx);
    }
  }
  if (base.length() == 0 && mqttTopicDistance.length() > 0) {
    const int idx = mqttTopicDistance.lastIndexOf('/');
    if (idx > 0) {
      base = mqttTopicDistance.substring(0, idx);
    }
  }
  if (base.length() == 0 && mqttUsername.length() > 0) {
    base = String("mcc/device/") + mqttUsername;
  }
  if (base.length() == 0) {
    return;
  }
  if (mqttTopicLatencyPing.length() == 0) {
    mqttTopicLatencyPing = base + "/latency/ping";
  }
  if (mqttTopicLatencyPong.length() == 0) {
    mqttTopicLatencyPong = base + "/latency/pong";
  }
}

static void mqttSubscribeDownlinkTopics() {
  ensureLatencyTopics();
  if (mqttTopicDistanceAck.length() > 0) {
    mqttClient.subscribe(mqttTopicDistanceAck.c_str(), 1);
    if (debugEnabled) {
      Serial.printf("DEBUG: MQTT subscribe ack topic=%s\n", mqttTopicDistanceAck.c_str());
    }
  }
  if (velosDownlinkTransport == "mqtt" && mqttTopicVelos.length() > 0) {
    mqttClient.subscribe(mqttTopicVelos.c_str(), 1);
    if (debugEnabled) {
      Serial.printf("DEBUG: MQTT subscribe velos topic=%s\n", mqttTopicVelos.c_str());
    }
  }
  // On-demand Admin RTT probe (idle until server publishes ping).
  if (mqttTopicLatencyPing.length() > 0) {
    mqttClient.subscribe(mqttTopicLatencyPing.c_str(), 0);
    if (debugEnabled) {
      Serial.printf("DEBUG: MQTT subscribe latency ping topic=%s\n", mqttTopicLatencyPing.c_str());
    }
  }
}

static void queueLatencyPong(const String& message) {
  ensureLatencyTopics();
  if (mqttTopicLatencyPong.length() == 0) {
    return;
  }
  StaticJsonDocument<192> doc;
  DeserializationError err = deserializeJson(doc, message);
  if (err) {
    return;
  }
  const char* probeId = doc["probe_id"] | "";
  if (probeId[0] == '\0') {
    return;
  }
  // Echo t0_ms so the server can compute RTT = now - t0 (wall clock).
  StaticJsonDocument<192> out;
  out["probe_id"] = probeId;
  out["t0_ms"] = doc["t0_ms"];
  latencyPongPayload = "";
  serializeJson(out, latencyPongPayload);
  latencyPongPending = true;
}

static void flushLatencyPong() {
  if (!latencyPongPending || latencyPongPayload.length() == 0) {
    return;
  }
  ensureLatencyTopics();
  if (mqttTopicLatencyPong.length() == 0 || !mqttClient.connected()) {
    return;
  }
  const bool ok = mqttClient.publish(
      mqttTopicLatencyPong.c_str(),
      latencyPongPayload.c_str(),
      false);
  latencyPongPending = false;
  if (debugEnabled) {
    Serial.printf("DEBUG: MQTT latency pong %s\n", ok ? "sent" : "FAILED");
  }
}

static void mqttReconnectAndSubscribe() {
  if (!mqttTransportWanted()) {
    if (mqttClient.connected()) {
      mqttClient.disconnect();
    }
    return;
  }
  if (mqttClient.connected()) {
    mqttClient.disconnect();
  }
  mqttEnsureConnected();
}

static void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  String message;
  message.reserve(length + 1);
  for (unsigned int i = 0; i < length; i++) {
    message += (char)payload[i];
  }
  String topicStr = String(topic);
  if (debugEnabled) {
    Serial.printf("DEBUG: MQTT rx topic=%s len=%u\n", topicStr.c_str(), length);
  }
  if (topicStr == mqttTopicDistanceAck || topicStr == mqttTopicVelos) {
    applyDisplayVelosFromResponse(message);
  } else if (mqttTopicLatencyPing.length() > 0 && topicStr == mqttTopicLatencyPing) {
    queueLatencyPong(message);
  }
}

void loadMqttSettingsFromNvs() {
  Preferences preferences;
  preferences.begin("config", true);
  distanceUplinkTransport = preferences.getString("dist_uplink", "http");
  velosDownlinkTransport = preferences.getString("velos_down", "http");
  gameRealtimeEnabled = preferences.getBool("game_rt", false);
  oledSteeringChevronsEnabled = preferences.getBool("oled_chev", false);
  mqttBrokerHost = preferences.getString("mqtt_host", "");
  mqttBrokerPort = (uint16_t)preferences.getUInt("mqtt_port", 1883);
  mqttUsername = preferences.getString("mqtt_user", "");
  mqttPassword = preferences.getString("mqtt_pass", "");
  mqttTopicDistance = preferences.getString("mqtt_t_dist", "");
  mqttTopicDistanceAck = preferences.getString("mqtt_t_dack", "");
  mqttTopicVelos = preferences.getString("mqtt_t_velos", "");
  mqttTopicMotion = preferences.getString("mqtt_t_motion", "");
  mqttTopicLatencyPing = preferences.getString("mqtt_t_lping", "");
  mqttTopicLatencyPong = preferences.getString("mqtt_t_lpong", "");
  gameSessionId = preferences.getString("game_sess", "");
  preferences.end();
  ensureLatencyTopics();
}

void applyMqttConfigFromServer(JsonObject config) {
  const String prevUplink = distanceUplinkTransport;
  const String prevDownlink = velosDownlinkTransport;
  const bool prevGameRt = gameRealtimeEnabled;
  const String prevHost = mqttBrokerHost;
  const uint16_t prevPort = mqttBrokerPort;
  const String prevUser = mqttUsername;
  const String prevPass = mqttPassword;
  const String prevDist = mqttTopicDistance;
  const String prevAck = mqttTopicDistanceAck;
  const String prevVelos = mqttTopicVelos;
  const String prevMotion = mqttTopicMotion;
  const String prevLPing = mqttTopicLatencyPing;
  const String prevLPong = mqttTopicLatencyPong;

  Preferences preferences;
  preferences.begin("config", false);

  if (config.containsKey("distance_uplink_transport")) {
    distanceUplinkTransport = config["distance_uplink_transport"].as<String>();
    preferences.putString("dist_uplink", distanceUplinkTransport);
  }
  if (config.containsKey("velos_downlink_transport")) {
    velosDownlinkTransport = config["velos_downlink_transport"].as<String>();
    preferences.putString("velos_down", velosDownlinkTransport);
  }
  if (config.containsKey("game_realtime_enabled")) {
    gameRealtimeEnabled = config["game_realtime_enabled"].as<bool>();
    preferences.putBool("game_rt", gameRealtimeEnabled);
  }
  if (config.containsKey("oled_steering_chevrons_enabled")) {
    oledSteeringChevronsEnabled = config["oled_steering_chevrons_enabled"].as<bool>();
    preferences.putBool("oled_chev", oledSteeringChevronsEnabled);
  }
  if (config.containsKey("mqtt_broker_host")) {
    mqttBrokerHost = config["mqtt_broker_host"].as<String>();
    preferences.putString("mqtt_host", mqttBrokerHost);
  }
  if (config.containsKey("mqtt_broker_port")) {
    mqttBrokerPort = (uint16_t)config["mqtt_broker_port"].as<uint16_t>();
    preferences.putUInt("mqtt_port", mqttBrokerPort);
  }
  if (config.containsKey("mqtt_username")) {
    mqttUsername = config["mqtt_username"].as<String>();
    preferences.putString("mqtt_user", mqttUsername);
  }
  if (config.containsKey("mqtt_password")) {
    mqttPassword = config["mqtt_password"].as<String>();
    preferences.putString("mqtt_pass", mqttPassword);
  }
  if (config.containsKey("mqtt_topic_distance")) {
    mqttTopicDistance = config["mqtt_topic_distance"].as<String>();
    preferences.putString("mqtt_t_dist", mqttTopicDistance);
  }
  if (config.containsKey("mqtt_topic_distance_ack")) {
    mqttTopicDistanceAck = config["mqtt_topic_distance_ack"].as<String>();
    preferences.putString("mqtt_t_dack", mqttTopicDistanceAck);
  }
  if (config.containsKey("mqtt_topic_velos")) {
    mqttTopicVelos = config["mqtt_topic_velos"].as<String>();
    preferences.putString("mqtt_t_velos", mqttTopicVelos);
  }
  if (config.containsKey("mqtt_topic_motion")) {
    mqttTopicMotion = config["mqtt_topic_motion"].as<String>();
    preferences.putString("mqtt_t_motion", mqttTopicMotion);
  }
  if (config.containsKey("mqtt_topic_latency_ping")) {
    mqttTopicLatencyPing = config["mqtt_topic_latency_ping"].as<String>();
    preferences.putString("mqtt_t_lping", mqttTopicLatencyPing);
  }
  if (config.containsKey("mqtt_topic_latency_pong")) {
    mqttTopicLatencyPong = config["mqtt_topic_latency_pong"].as<String>();
    preferences.putString("mqtt_t_lpong", mqttTopicLatencyPong);
  }
  if (config.containsKey("game_session_id")) {
    gameSessionId = config["game_session_id"].as<String>();
    preferences.putString("game_sess", gameSessionId);
  }
  preferences.end();

  const bool mqttChanged =
      prevUplink != distanceUplinkTransport
      || prevDownlink != velosDownlinkTransport
      || prevGameRt != gameRealtimeEnabled
      || prevHost != mqttBrokerHost
      || prevPort != mqttBrokerPort
      || prevUser != mqttUsername
      || prevPass != mqttPassword
      || prevDist != mqttTopicDistance
      || prevAck != mqttTopicDistanceAck
      || prevVelos != mqttTopicVelos
      || prevMotion != mqttTopicMotion
      || prevLPing != mqttTopicLatencyPing
      || prevLPong != mqttTopicLatencyPong;
  if (mqttChanged) {
    if (debugEnabled) {
      Serial.println("DEBUG: MQTT config changed, reconnecting");
    }
    mqttReconnectAndSubscribe();
  }
}

bool mqttTransportWanted() {
  return distanceUplinkTransport == "mqtt"
      || velosDownlinkTransport == "mqtt"
      || gameRealtimeEnabled;
}

bool distanceUplinkUsesMqtt() {
  return distanceUplinkTransport == "mqtt";
}

bool velosDownlinkUsesMqtt() {
  return velosDownlinkTransport == "mqtt";
}

bool mqttIsConnected() {
  return mqttClient.connected();
}

bool mqttEnsureConnected() {
  if (!mqttTransportWanted() || WiFi.status() != WL_CONNECTED) {
    return false;
  }
  if (mqttBrokerHost.length() == 0 || mqttTopicDistance.length() == 0) {
    return false;
  }
  if (mqttClient.connected()) {
    return true;
  }
  mqttClient.setServer(mqttBrokerHost.c_str(), mqttBrokerPort);
  mqttClient.setCallback(onMqttMessage);
  mqttClient.setBufferSize(512);
  String clientId = "mcc-" + mqttUsername;
  bool ok = mqttClient.connect(
      clientId.c_str(),
      mqttUsername.c_str(),
      mqttPassword.c_str());
  if (!ok) {
    return false;
  }
  mqttSubscribeDownlinkTopics();
  return true;
}

void mqttLoop() {
  if (mqttClient.connected()) {
    mqttClient.loop();
    flushLatencyPong();
  } else if (mqttTransportWanted()) {
    mqttEnsureConnected();
  }
}

int publishDistanceMqtt(const String& jsonPayload, bool debugEnabled) {
  if (!mqttEnsureConnected()) {
    return -1;
  }
  StaticJsonDocument<384> doc;
  DeserializationError err = deserializeJson(doc, jsonPayload);
  if (err) {
    return -2;
  }
  mqttDistanceSeq++;
  if (mqttBootId == 0) {
    mqttBootId = static_cast<uint32_t>(esp_random());
    if (mqttBootId == 0) {
      mqttBootId = 1;
    }
  }
  doc["seq"] = mqttDistanceSeq;
  doc["boot_id"] = mqttBootId;
  String payload;
  serializeJson(doc, payload);

  bool published = mqttClient.publish(
      mqttTopicDistance.c_str(),
      payload.c_str(),
      false);
  if (debugEnabled) {
    Serial.printf("DEBUG: MQTT publish distance topic=%s seq=%lu boot_id=%lu\n",
                  mqttTopicDistance.c_str(),
                  (unsigned long)mqttDistanceSeq,
                  (unsigned long)mqttBootId);
  }
  if (!published) {
    return -3;
  }
  unsigned long start = millis();
  while (millis() - start < 2000) {
    mqttClient.loop();
    delay(5);
  }
  return 200;
}

void publishMotionTelemetry(float speedKmh, float steeringDeg, bool debugEnabled) {
  if (!gameRealtimeEnabled || gameSessionId.length() == 0) {
    return;
  }
  if (mqttTopicMotion.length() == 0) {
    return;
  }
  float speedMps = speedKmh / 3.6f;
  if (speedMps < 0.0f) {
    speedMps = 0.0f;
  }
  const bool idle = (speedMps < MOTION_IDLE_SPEED_MPS)
      && (fabsf(steeringDeg) < MOTION_IDLE_STEER_DEG);
  const unsigned long intervalMs = idle ? MOTION_IDLE_INTERVAL_MS : MOTION_INTERVAL_MS;
  unsigned long now = millis();
  if (now - lastMotionPublishMs < intervalMs) {
    return;
  }
  lastMotionPublishMs = now;
  if (!mqttEnsureConnected()) {
    return;
  }
  mqttMotionSeq++;
  StaticJsonDocument<256> doc;
  doc["schema_version"] = 1;
  doc["device_id"] = mqttUsername;
  doc["game_session_id"] = gameSessionId;
  doc["seq"] = mqttMotionSeq;
  doc["device_ts_ms"] = (uint64_t)now;
  doc["speed_mps"] = speedMps;
  doc["steering_deg"] = steeringDeg;
  String payload;
  serializeJson(doc, payload);
  // PubSubClient 3-arg publish: QoS 0, retained=false — low broker load for multi-box.
  bool ok = mqttClient.publish(mqttTopicMotion.c_str(), payload.c_str(), false);
  if (debugEnabled) {
    Serial.printf(
        "DEBUG: MQTT motion %s speed=%.2f m/s steer=%.1f deg seq=%lu topic=%s\n",
        ok ? "published" : "FAILED",
        speedMps,
        steeringDeg,
        (unsigned long)mqttMotionSeq,
        mqttTopicMotion.c_str()
    );
  }
}