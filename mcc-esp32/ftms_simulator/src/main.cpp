/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * FTMS Indoor Bike peripheral simulator for HIL DEV-LAB.
 * GATT 0x1826 / 0x2ACC / 0x2AD2 / 0x2AD9 — no WiFi.
 */

#include <Arduino.h>
#include <Wire.h>
#include <NimBLEDevice.h>
#include <U8g2lib.h>
#include <cstdarg>
#include <cstring>
#include <cstdlib>
#include <cmath>

#ifndef OLED_SDA_PIN
#define OLED_SDA_PIN 21
#endif
#ifndef OLED_SCL_PIN
#define OLED_SCL_PIN 22
#endif
#ifndef OLED_RST_PIN
#define OLED_RST_PIN -1
#endif
#ifndef LED_PIN
#define LED_PIN 2
#endif

static constexpr uint16_t UUID_FTMS = 0x1826;
static constexpr uint16_t UUID_FEATURE = 0x2ACC;
static constexpr uint16_t UUID_INDOOR_BIKE = 0x2AD2;
static constexpr uint16_t UUID_CONTROL_POINT = 0x2AD9;

static constexpr const char* ADV_NAME = "MCC-FTMS-SIM";
static constexpr const char* LOG_PREFIX = "[FTMS-SIM]";

// FTMS Control Point opcodes
static constexpr uint8_t OPC_REQUEST_CONTROL = 0x00;
static constexpr uint8_t OPC_RESET = 0x01;
static constexpr uint8_t OPC_SET_TARGET_INCLINATION = 0x03;
static constexpr uint8_t OPC_SET_TARGET_POWER = 0x05;
static constexpr uint8_t OPC_RESPONSE = 0x80;
static constexpr uint8_t CP_SUCCESS = 0x01;
static constexpr uint8_t CP_NOT_SUPPORTED = 0x02;
static constexpr uint8_t CP_INVALID_PARAM = 0x03;
static constexpr uint8_t CP_OP_FAILED = 0x04;
static constexpr uint8_t CP_CONTROL_NOT_PERMITTED = 0x05;

struct SimState {
  float speedKmh = 25.0f;
  float cadenceRpm = 80.0f;
  float powerW = 150.0f;
  float targetPowerW = 150.0f;
  float targetGradePct = 0.0f;
  bool connected = false;
  bool controlGranted = false;
  bool oledDirty = true;
  bool debug = true;
  bool rampActive = false;
  float rampTargetSpeed = 25.0f;
  float rampStep = 0.5f;
  uint32_t rampIntervalMs = 1000;
  uint32_t lastRampMs = 0;
  uint32_t lastNotifyMs = 0;
  uint32_t lastDebugTelemetryMs = 0;
  float lastLoggedSpeed = -1.0f;
  float lastLoggedCadence = -1.0f;
  float lastLoggedPower = -1.0f;
  char peerMac[18] = "";
  // Feature bits: cadence + power measurement; target power + inclination
  uint32_t machineFeatures = (1u << 1) | (1u << 14);  // cadence, power
  uint32_t targetFeatures = (1u << 1) | (1u << 3);     // inclination, power target
};

static SimState g;
static U8G2_SSD1306_128X64_NONAME_F_HW_I2C gDisplay(
    U8G2_R0, /* reset=*/ OLED_RST_PIN, /* clock=*/ OLED_SCL_PIN, /* data=*/ OLED_SDA_PIN);

static NimBLEServer* gServer = nullptr;
static NimBLECharacteristic* gIndoorBike = nullptr;
static NimBLECharacteristic* gControlPoint = nullptr;
static NimBLECharacteristic* gFeature = nullptr;
static String gCliLine;

static void dbg(const char* fmt, ...) {
  if (!g.debug) {
    return;
  }
  char buf[192];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  Serial.printf("%s %s\n", LOG_PREFIX, buf);
}

static void writeFeatureValue() {
  uint8_t raw[8];
  raw[0] = static_cast<uint8_t>(g.machineFeatures & 0xFF);
  raw[1] = static_cast<uint8_t>((g.machineFeatures >> 8) & 0xFF);
  raw[2] = static_cast<uint8_t>((g.machineFeatures >> 16) & 0xFF);
  raw[3] = static_cast<uint8_t>((g.machineFeatures >> 24) & 0xFF);
  raw[4] = static_cast<uint8_t>(g.targetFeatures & 0xFF);
  raw[5] = static_cast<uint8_t>((g.targetFeatures >> 8) & 0xFF);
  raw[6] = static_cast<uint8_t>((g.targetFeatures >> 16) & 0xFF);
  raw[7] = static_cast<uint8_t>((g.targetFeatures >> 24) & 0xFF);
  if (gFeature != nullptr) {
    gFeature->setValue(raw, sizeof(raw));
  }
}

static size_t encodeIndoorBike(uint8_t* out, size_t cap) {
  if (cap < 8) {
    return 0;
  }
  // Flags: Instantaneous Speed (bit0=0), Cadence (bit2), Power (bit6)
  const uint16_t flags = 0x0004 | 0x0040;
  size_t i = 0;
  out[i++] = static_cast<uint8_t>(flags & 0xFF);
  out[i++] = static_cast<uint8_t>((flags >> 8) & 0xFF);
  const uint16_t speed = static_cast<uint16_t>(lroundf(g.speedKmh * 100.0f));
  out[i++] = static_cast<uint8_t>(speed & 0xFF);
  out[i++] = static_cast<uint8_t>((speed >> 8) & 0xFF);
  const uint16_t cad = static_cast<uint16_t>(lroundf(g.cadenceRpm * 2.0f));
  out[i++] = static_cast<uint8_t>(cad & 0xFF);
  out[i++] = static_cast<uint8_t>((cad >> 8) & 0xFF);
  const int16_t pwr = static_cast<int16_t>(lroundf(g.powerW));
  out[i++] = static_cast<uint8_t>(pwr & 0xFF);
  out[i++] = static_cast<uint8_t>((static_cast<uint16_t>(pwr) >> 8) & 0xFF);
  return i;
}

static void notifyIndoorBike(bool forceDebug = false) {
  if (gIndoorBike == nullptr || !g.connected) {
    return;
  }
  uint8_t payload[16];
  const size_t n = encodeIndoorBike(payload, sizeof(payload));
  if (n == 0) {
    return;
  }
  gIndoorBike->setValue(payload, n);
  gIndoorBike->notify();
  g.oledDirty = true;

  const uint32_t now = millis();
  const bool changed =
      fabsf(g.speedKmh - g.lastLoggedSpeed) >= 0.05f
      || fabsf(g.cadenceRpm - g.lastLoggedCadence) >= 0.5f
      || fabsf(g.powerW - g.lastLoggedPower) >= 1.0f;
  if (forceDebug || changed || (now - g.lastDebugTelemetryMs) >= 1000) {
    dbg("notify v=%.1f cad=%.0f W=%.0f", g.speedKmh, g.cadenceRpm, g.powerW);
    g.lastLoggedSpeed = g.speedKmh;
    g.lastLoggedCadence = g.cadenceRpm;
    g.lastLoggedPower = g.powerW;
    g.lastDebugTelemetryMs = now;
  }
}

static void sendControlResponse(uint8_t requestOp, uint8_t result) {
  if (gControlPoint == nullptr) {
    return;
  }
  uint8_t resp[3] = {OPC_RESPONSE, requestOp, result};
  gControlPoint->setValue(resp, sizeof(resp));
  gControlPoint->indicate();
  dbg("cp response op=0x%02X result=0x%02X", requestOp, result);
}

static void handleControlPoint(const uint8_t* data, size_t len) {
  if (data == nullptr || len < 1) {
    return;
  }
  char hex[48];
  size_t h = 0;
  for (size_t i = 0; i < len && h + 3 < sizeof(hex); i++) {
    h += snprintf(hex + h, sizeof(hex) - h, "%02X", data[i]);
    if (i + 1 < len && h + 1 < sizeof(hex)) {
      hex[h++] = ' ';
      hex[h] = '\0';
    }
  }
  dbg("cp write len=%u hex=%s", static_cast<unsigned>(len), hex);

  const uint8_t op = data[0];
  if (op == OPC_REQUEST_CONTROL) {
    g.controlGranted = true;
    sendControlResponse(op, CP_SUCCESS);
    g.oledDirty = true;
    return;
  }
  if (op == OPC_RESET) {
    g.targetPowerW = 150.0f;
    g.targetGradePct = 0.0f;
    g.controlGranted = false;
    sendControlResponse(op, CP_SUCCESS);
    g.oledDirty = true;
    return;
  }
  if (!g.controlGranted) {
    sendControlResponse(op, CP_CONTROL_NOT_PERMITTED);
    return;
  }
  if (op == OPC_SET_TARGET_POWER) {
    if ((g.targetFeatures & (1u << 3)) == 0) {
      sendControlResponse(op, CP_NOT_SUPPORTED);
      return;
    }
    if (len < 3) {
      sendControlResponse(op, CP_INVALID_PARAM);
      return;
    }
    const int16_t watts = static_cast<int16_t>(data[1] | (static_cast<uint16_t>(data[2]) << 8));
    g.targetPowerW = static_cast<float>(watts);
    g.powerW = g.targetPowerW;
    dbg("cp target power W=%.0f", g.targetPowerW);
    sendControlResponse(op, CP_SUCCESS);
    g.oledDirty = true;
    notifyIndoorBike(true);
    return;
  }
  if (op == OPC_SET_TARGET_INCLINATION) {
    if ((g.targetFeatures & (1u << 1)) == 0) {
      sendControlResponse(op, CP_NOT_SUPPORTED);
      return;
    }
    if (len < 3) {
      sendControlResponse(op, CP_INVALID_PARAM);
      return;
    }
    const int16_t raw = static_cast<int16_t>(data[1] | (static_cast<uint16_t>(data[2]) << 8));
    // Unit: 0.1 percent
    g.targetGradePct = static_cast<float>(raw) * 0.1f;
    dbg("cp target grade %%=%.1f", g.targetGradePct);
    sendControlResponse(op, CP_SUCCESS);
    g.oledDirty = true;
    return;
  }
  sendControlResponse(op, CP_NOT_SUPPORTED);
}

class ServerCallbacks : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* /*server*/, NimBLEConnInfo& connInfo) override {
    g.connected = true;
    g.controlGranted = false;
    const std::string addr = connInfo.getAddress().toString();
    strncpy(g.peerMac, addr.c_str(), sizeof(g.peerMac) - 1);
    g.peerMac[sizeof(g.peerMac) - 1] = '\0';
    dbg("connect peer=%s", g.peerMac);
    g.oledDirty = true;
    digitalWrite(LED_PIN, HIGH);
  }

  void onDisconnect(NimBLEServer* /*server*/, NimBLEConnInfo& /*connInfo*/, int reason) override {
    dbg("disconnect peer=%s reason=%d", g.peerMac[0] ? g.peerMac : "?", reason);
    g.connected = false;
    g.controlGranted = false;
    g.peerMac[0] = '\0';
    g.oledDirty = true;
    digitalWrite(LED_PIN, LOW);
    NimBLEDevice::startAdvertising();
    dbg("advertising restart");
  }
};

class ControlPointCallbacks : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* chr, NimBLEConnInfo& /*connInfo*/) override {
    std::string v = chr->getValue();
    handleControlPoint(reinterpret_cast<const uint8_t*>(v.data()), v.size());
  }
};

static void drawOled() {
  if (!g.oledDirty) {
    return;
  }
  g.oledDirty = false;
  gDisplay.clearBuffer();
  gDisplay.setFont(u8g2_font_6x12_tf);

  char line[32];
  snprintf(line, sizeof(line), "%s FTMS-SIM", g.connected ? "CONN" : "ADV");
  gDisplay.drawStr(0, 12, line);

  snprintf(line, sizeof(line), "v:%.1f cad:%.0f", g.speedKmh, g.cadenceRpm);
  gDisplay.drawStr(0, 28, line);

  snprintf(line, sizeof(line), "W:%.0f", g.powerW);
  gDisplay.drawStr(0, 44, line);

  snprintf(line, sizeof(line), "tgt W:%.0f %%:%.1f", g.targetPowerW, g.targetGradePct);
  gDisplay.drawStr(0, 60, line);

  gDisplay.sendBuffer();
}

static void printHelp() {
  Serial.printf("%s commands:\n", LOG_PREFIX);
  Serial.println("  SET SPEED=<km/h> | CADENCE=<rpm> | POWER=<W>");
  Serial.println("  SET FEATURES=<machine_hex>,<target_hex>");
  Serial.println("  SIMULATE RAMP <target_kmh> [step] [interval_ms]");
  Serial.println("  GET STATUS");
  Serial.println("  DEBUG ON|OFF");
  Serial.println("  HELP");
}

static void printStatusJson() {
  Serial.printf(
      "%s {\"connected\":%s,\"speed_kmh\":%.2f,\"cadence_rpm\":%.1f,\"power_w\":%.1f,"
      "\"target_power_w\":%.1f,\"target_grade_pct\":%.2f,\"control\":%s,"
      "\"machine_features\":\"0x%08lX\",\"target_features\":\"0x%08lX\",\"peer\":\"%s\"}\n",
      LOG_PREFIX,
      g.connected ? "true" : "false",
      g.speedKmh,
      g.cadenceRpm,
      g.powerW,
      g.targetPowerW,
      g.targetGradePct,
      g.controlGranted ? "true" : "false",
      static_cast<unsigned long>(g.machineFeatures),
      static_cast<unsigned long>(g.targetFeatures),
      g.peerMac[0] ? g.peerMac : "");
}

static bool parseKvFloat(const String& token, const char* key, float* out) {
  String prefix = String(key) + "=";
  if (!token.startsWith(prefix)) {
    return false;
  }
  *out = token.substring(prefix.length()).toFloat();
  return true;
}

static void handleCli(const String& raw) {
  String line = raw;
  line.trim();
  if (line.length() == 0) {
    return;
  }
  dbg("cli: %s", line.c_str());

  String upper = line;
  upper.toUpperCase();

  if (upper == "HELP" || upper == "?") {
    printHelp();
    return;
  }
  if (upper == "GET STATUS" || upper == "STATUS") {
    printStatusJson();
    return;
  }
  if (upper == "DEBUG ON") {
    g.debug = true;
    Serial.printf("%s debug=on\n", LOG_PREFIX);
    return;
  }
  if (upper == "DEBUG OFF") {
    g.debug = false;
    Serial.printf("%s debug=off\n", LOG_PREFIX);
    return;
  }
  if (upper.startsWith("SIMULATE RAMP")) {
    // SIMULATE RAMP <target> [step] [interval_ms]
    float target = g.speedKmh;
    float step = 0.5f;
    unsigned long interval = 1000;
    int n = sscanf(line.c_str(), "%*s %*s %f %f %lu", &target, &step, &interval);
    if (n < 1) {
      Serial.printf("%s ERR SIMULATE RAMP needs target speed\n", LOG_PREFIX);
      return;
    }
    g.rampActive = true;
    g.rampTargetSpeed = target;
    g.rampStep = (step > 0.01f) ? step : 0.5f;
    g.rampIntervalMs = (interval > 50) ? static_cast<uint32_t>(interval) : 1000;
    g.lastRampMs = millis();
    dbg("ramp start target=%.1f step=%.2f interval=%lu", g.rampTargetSpeed, g.rampStep,
        static_cast<unsigned long>(g.rampIntervalMs));
    g.oledDirty = true;
    return;
  }
  if (upper.startsWith("SET FEATURES=")) {
    unsigned mach = 0;
    unsigned tgt = 0;
    if (sscanf(line.c_str(), "%*[^=]=%x,%x", &mach, &tgt) >= 1) {
      g.machineFeatures = mach;
      if (sscanf(line.c_str(), "%*[^=]=%*x,%x", &tgt) == 1) {
        g.targetFeatures = tgt;
      }
      writeFeatureValue();
      dbg("features machine=0x%08lX target=0x%08lX",
          static_cast<unsigned long>(g.machineFeatures),
          static_cast<unsigned long>(g.targetFeatures));
      g.oledDirty = true;
      return;
    }
    Serial.printf("%s ERR SET FEATURES=<machine_hex>,<target_hex>\n", LOG_PREFIX);
    return;
  }
  if (upper.startsWith("SET ")) {
    // Support SET SPEED=.. CADENCE=.. POWER=.. in one line
    int start = 4;
    while (start < static_cast<int>(line.length())) {
      while (start < static_cast<int>(line.length()) && line[start] == ' ') {
        start++;
      }
      int end = start;
      while (end < static_cast<int>(line.length()) && line[end] != ' ') {
        end++;
      }
      if (end <= start) {
        break;
      }
      String tok = line.substring(start, end);
      String tokU = tok;
      tokU.toUpperCase();
      float v = 0.0f;
      if (parseKvFloat(tokU, "SPEED", &v)) {
        g.speedKmh = v;
        g.rampActive = false;
      } else if (parseKvFloat(tokU, "CADENCE", &v)) {
        g.cadenceRpm = v;
      } else if (parseKvFloat(tokU, "POWER", &v)) {
        g.powerW = v;
        g.targetPowerW = v;
      } else {
        Serial.printf("%s ERR unknown SET token: %s\n", LOG_PREFIX, tok.c_str());
      }
      start = end;
    }
    g.oledDirty = true;
    notifyIndoorBike(true);
    return;
  }

  Serial.printf("%s ERR unknown command (HELP)\n", LOG_PREFIX);
}

static void pollSerial() {
  while (Serial.available() > 0) {
    const char c = static_cast<char>(Serial.read());
    if (c == '\r') {
      continue;
    }
    if (c == '\n') {
      handleCli(gCliLine);
      gCliLine = "";
      continue;
    }
    if (gCliLine.length() < 120) {
      gCliLine += c;
    }
  }
}

static void setupBle() {
  NimBLEDevice::init(ADV_NAME);
  NimBLEDevice::setPower(ESP_PWR_LVL_P9);

  gServer = NimBLEDevice::createServer();
  gServer->setCallbacks(new ServerCallbacks());

  NimBLEService* svc = gServer->createService(NimBLEUUID(UUID_FTMS));

  gFeature = svc->createCharacteristic(
      NimBLEUUID(UUID_FEATURE),
      NIMBLE_PROPERTY::READ);
  writeFeatureValue();

  gIndoorBike = svc->createCharacteristic(
      NimBLEUUID(UUID_INDOOR_BIKE),
      NIMBLE_PROPERTY::NOTIFY | NIMBLE_PROPERTY::READ);

  gControlPoint = svc->createCharacteristic(
      NimBLEUUID(UUID_CONTROL_POINT),
      NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::INDICATE);
  gControlPoint->setCallbacks(new ControlPointCallbacks());

  gServer->start();

  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(NimBLEUUID(UUID_FTMS));
  adv->setName(ADV_NAME);
  adv->enableScanResponse(true);
  adv->start();
  dbg("advertising as %s service=0x%04X", ADV_NAME, UUID_FTMS);
}

void setup() {
  Serial.begin(115200);
  delay(200);
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);

  Serial.printf("%s boot free_heap=%u\n", LOG_PREFIX, static_cast<unsigned>(ESP.getFreeHeap()));

  // OLED is optional for HIL; short Wire timeout avoids hang if display missing.
  Wire.begin(OLED_SDA_PIN, OLED_SCL_PIN);
  Wire.setTimeOut(50);
  gDisplay.begin();
  gDisplay.setContrast(200);
  g.oledDirty = true;
  drawOled();
  Serial.printf("%s OLED ok\n", LOG_PREFIX);

  setupBle();
  Serial.printf("%s BLE up free_heap=%u\n", LOG_PREFIX, static_cast<unsigned>(ESP.getFreeHeap()));
  printHelp();
  g.oledDirty = true;
}

void loop() {
  pollSerial();

  const uint32_t now = millis();
  if (g.rampActive && (now - g.lastRampMs) >= g.rampIntervalMs) {
    g.lastRampMs = now;
    const float d = g.rampTargetSpeed - g.speedKmh;
    if (fabsf(d) <= g.rampStep) {
      g.speedKmh = g.rampTargetSpeed;
      g.rampActive = false;
      dbg("ramp done speed=%.1f", g.speedKmh);
    } else {
      g.speedKmh += (d > 0.0f) ? g.rampStep : -g.rampStep;
    }
    g.oledDirty = true;
  }

  if (g.connected && (now - g.lastNotifyMs) >= 500) {
    g.lastNotifyMs = now;
    notifyIndoorBike(false);
  }

  drawOled();
  delay(5);
}
