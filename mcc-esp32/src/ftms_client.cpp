/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "ftms_client.h"

#include "shared_state.h"

#include <cmath>
#include <cstring>

#ifdef ENABLE_FTMS
#include <NimBLEDevice.h>
#endif

namespace {

FtmsSample gLast;
bool gActive = false;
bool gRuntimeEnabled = false;
bool gAutoConnectPaused = false;
FtmsLinkState gLink = FtmsLinkState::Off;
FtmsControlMode gMode = FtmsControlMode::Power;
float gTargetPowerW = 150.0f;
float gTargetGradePct = 0.0f;
FtmsCapabilities gCaps;
bool gDiscoveryDirty = false;
char gNameFilter[32] = "";
char gBoundMac[18] = "";
char gBoundName[32] = "";

FtmsScanHit gScanHits[FTMS_SCAN_MAX_HITS];
size_t gScanHitCount = 0;
#ifdef ENABLE_FTMS
bool gListScanMode = false;
uint32_t gListScanUntilMs = 0;
#endif

constexpr float kPowerStepW = 5.0f;
constexpr float kGradeStepPct = 0.5f;
constexpr uint8_t kOpcRequestControl = 0x00;
constexpr uint8_t kOpcSetTargetInclination = 0x03;
constexpr uint8_t kOpcSetTargetPower = 0x05;

uint16_t readLe16(const uint8_t* p) {
  return static_cast<uint16_t>(p[0] | (static_cast<uint16_t>(p[1]) << 8));
}

int16_t readLe16s(const uint8_t* p) {
  return static_cast<int16_t>(readLe16(p));
}

#ifdef ENABLE_FTMS
uint32_t readLe32(const uint8_t* p) {
  return static_cast<uint32_t>(p[0])
      | (static_cast<uint32_t>(p[1]) << 8)
      | (static_cast<uint32_t>(p[2]) << 16)
      | (static_cast<uint32_t>(p[3]) << 24);
}
#endif

void normalizeMacInPlace(char* mac, size_t cap) {
  if (mac == nullptr || cap == 0) {
    return;
  }
  for (size_t i = 0; i < cap && mac[i] != '\0'; i++) {
    if (mac[i] >= 'A' && mac[i] <= 'F') {
      mac[i] = static_cast<char>(mac[i] - 'A' + 'a');
    }
  }
}

#ifdef ENABLE_FTMS
bool macEqualIgnoreCase(const char* a, const char* b) {
  if (a == nullptr || b == nullptr) {
    return false;
  }
  char ca[18];
  char cb[18];
  strncpy(ca, a, sizeof(ca) - 1);
  ca[sizeof(ca) - 1] = '\0';
  strncpy(cb, b, sizeof(cb) - 1);
  cb[sizeof(cb) - 1] = '\0';
  normalizeMacInPlace(ca, sizeof(ca));
  normalizeMacInPlace(cb, sizeof(cb));
  return strcmp(ca, cb) == 0;
}
#endif

#ifdef ENABLE_FTMS

NimBLEClient* gBleClient = nullptr;
NimBLERemoteCharacteristic* gBikeChar = nullptr;
NimBLERemoteCharacteristic* gCpChar = nullptr;
bool gDoConnect = false;
bool gPeerAddrValid = false;
NimBLEAddress gPeerAddr;
bool gScanning = false;
bool gBleInited = false;
bool gClientCleanupPending = false;
bool gBoundPeerDirty = false;
bool gLostStackRestartDone = false;
uint8_t gBoundAddrType = BLE_ADDR_PUBLIC;
uint32_t gLastScanStartMs = 0;
uint32_t gLastControlMs = 0;
uint32_t gLastScanMissLogMs = 0;
uint32_t gLostSinceMs = 0;
uint32_t gLastDirectConnectMs = 0;
bool gWantControl = true;

void ensureBleStack() {
  if (gBleInited) {
    return;
  }
  NimBLEDevice::init("");
  NimBLEDevice::setPower(ESP_PWR_LVL_P6);
  gBleInited = true;
}

void applyFeatureBytes(const uint8_t* data, size_t len) {
  if (data == nullptr || len < 8) {
    return;
  }
  gCaps.machineFeatures = readLe32(data);
  gCaps.targetFeatures = readLe32(data + 4);
  gCaps.hasCadence = (gCaps.machineFeatures & (1u << 1)) != 0;
  gCaps.hasPower = (gCaps.machineFeatures & (1u << 14)) != 0;
  gCaps.targetInclination = (gCaps.targetFeatures & (1u << 1)) != 0;
  gCaps.targetPower = (gCaps.targetFeatures & (1u << 3)) != 0;
  gCaps.valid = true;
  gDiscoveryDirty = true;
}

void onNotify(NimBLERemoteCharacteristic* /*c*/, uint8_t* data, size_t length, bool /*isNotify*/) {
  FtmsSample s;
  if (!ftmsParseIndoorBikeData(data, length, &s)) {
    return;
  }
  gLast = s;
  gActive = true;
  gLink = FtmsLinkState::Connected;
}

class ClientCallbacks : public NimBLEClientCallbacks {
  void onConnect(NimBLEClient* /*c*/) override {
    gLink = FtmsLinkState::Connected;
  }
  void onDisconnect(NimBLEClient* /*c*/, int reason) override {
    Serial.printf("DEBUG: FTMS disconnect reason=%d — will rescan\n", reason);
    gActive = false;
    gBikeChar = nullptr;
    gCpChar = nullptr;
    gLink = FtmsLinkState::Lost;
    gDoConnect = false;
    gLostSinceMs = millis();
    gLostStackRestartDone = false;
    gLastDirectConnectMs = 0;
    // Defer deleteClient to loop (unsafe inside NimBLE callback).
    gClientCleanupPending = true;
    gLastScanStartMs = 0;
  }
};

bool nameMatchesBound(const std::string& name) {
  if (gBoundName[0] == '\0' || name.empty()) {
    return false;
  }
  if (name == gBoundName) {
    return true;
  }
  // Trainers often keep a stable local name while the random MAC changes on reboot.
  if (name.find(gBoundName) != std::string::npos) {
    return true;
  }
  return false;
}

void adoptBoundPeerFromAdvert(const char* mac, const std::string& name, uint8_t addrType) {
  if (mac == nullptr || mac[0] == '\0') {
    return;
  }
  if (!macEqualIgnoreCase(gBoundMac, mac)) {
    Serial.printf("DEBUG: FTMS rebind MAC %s -> %s (name=%s type=%u)\n",
                  gBoundMac[0] ? gBoundMac : "(none)",
                  mac,
                  name.c_str(),
                  static_cast<unsigned>(addrType));
    strncpy(gBoundMac, mac, sizeof(gBoundMac) - 1);
    gBoundMac[sizeof(gBoundMac) - 1] = '\0';
    gBoundPeerDirty = true;
  }
  if (gBoundAddrType != addrType) {
    gBoundAddrType = addrType;
    gBoundPeerDirty = true;
  }
  if (!name.empty() && gBoundName[0] == '\0') {
    strncpy(gBoundName, name.c_str(), sizeof(gBoundName) - 1);
    gBoundName[sizeof(gBoundName) - 1] = '\0';
    gBoundPeerDirty = true;
  }
}

void addScanHit(const NimBLEAdvertisedDevice* advertisedDevice) {
  if (advertisedDevice == nullptr || gScanHitCount >= FTMS_SCAN_MAX_HITS) {
    return;
  }
  char mac[18];
  snprintf(mac, sizeof(mac), "%s", advertisedDevice->getAddress().toString().c_str());
  normalizeMacInPlace(mac, sizeof(mac));
  for (size_t i = 0; i < gScanHitCount; i++) {
    if (macEqualIgnoreCase(gScanHits[i].mac, mac)) {
      if (advertisedDevice->getRSSI() > gScanHits[i].rssi) {
        gScanHits[i].rssi = advertisedDevice->getRSSI();
      }
      gScanHits[i].addrType = advertisedDevice->getAddress().getType();
      return;
    }
  }
  FtmsScanHit& hit = gScanHits[gScanHitCount++];
  strncpy(hit.name, advertisedDevice->getName().c_str(), sizeof(hit.name) - 1);
  hit.name[sizeof(hit.name) - 1] = '\0';
  strncpy(hit.mac, mac, sizeof(hit.mac) - 1);
  hit.mac[sizeof(hit.mac) - 1] = '\0';
  hit.rssi = advertisedDevice->getRSSI();
  hit.addrType = advertisedDevice->getAddress().getType();
}

class ScanCallbacks : public NimBLEScanCallbacks {
  void onResult(const NimBLEAdvertisedDevice* advertisedDevice) override {
    if (advertisedDevice == nullptr) {
      return;
    }

    char seen[18];
    snprintf(seen, sizeof(seen), "%s", advertisedDevice->getAddress().toString().c_str());
    normalizeMacInPlace(seen, sizeof(seen));
    const bool hasFtmsUuid =
        advertisedDevice->isAdvertisingService(NimBLEUUID(FTMS_SERVICE_UUID));
    const std::string name = advertisedDevice->getName();

    if (gListScanMode) {
      // Pairing list: FTMS UUID preferred; also accept name-filter hits so a
      // restarted trainer that omits 0x1826 in ADV still appears.
      if (!hasFtmsUuid) {
        if (gNameFilter[0] == '\0' || name.find(gNameFilter) == std::string::npos) {
          return;
        }
      } else if (gNameFilter[0] != '\0' && name.find(gNameFilter) == std::string::npos) {
        return;
      }
      addScanHit(advertisedDevice);
      return;
    }

    // Normal operation: reconnect by bound MAC, or by bound BLE name when the
    // trainer reboots with a new random address (common on Magene/D100-class).
    if (gAutoConnectPaused) {
      return;
    }
    const bool macOk = gBoundMac[0] != '\0' && macEqualIgnoreCase(seen, gBoundMac);
    // Prefer FTMS UUID with name; exact bound name alone is enough after reboot
    // when ADV omits 0x1826 until the central reconnects.
    const bool nameOk =
        nameMatchesBound(name) && (hasFtmsUuid || macOk || name == std::string(gBoundName));
    if (!macOk && !nameOk) {
      // Occasional breadcrumb while hunting after peer reboot.
      if (hasFtmsUuid || !name.empty()) {
        const uint32_t now = millis();
        if ((now - gLastScanMissLogMs) > 4000) {
          gLastScanMissLogMs = now;
          Serial.printf("DEBUG: FTMS seen mac=%s name='%s' uuid=%d (want mac=%s name='%s')\n",
                        seen,
                        name.c_str(),
                        hasFtmsUuid ? 1 : 0,
                        gBoundMac[0] ? gBoundMac : "(none)",
                        gBoundName);
        }
      }
      return;
    }

    NimBLEDevice::getScan()->stop();
    gScanning = false;
    gPeerAddr = advertisedDevice->getAddress();
    gPeerAddrValid = true;
    adoptBoundPeerFromAdvert(seen, name, gPeerAddr.getType());
    strncpy(gCaps.bleName, name.c_str(), sizeof(gCaps.bleName) - 1);
    gCaps.bleName[sizeof(gCaps.bleName) - 1] = '\0';
    snprintf(gCaps.bleMac, sizeof(gCaps.bleMac), "%s", seen);
    gDoConnect = true;
    Serial.printf("DEBUG: FTMS peer matched %s (%s) via=%s ftms_uuid=%d type=%u — connecting\n",
                  seen,
                  gCaps.bleName,
                  macOk ? "mac" : "name",
                  hasFtmsUuid ? 1 : 0,
                  static_cast<unsigned>(gPeerAddr.getType()));
  }
};

static ScanCallbacks gScanCallbacks;

void abandonBleClient() {
  gBikeChar = nullptr;
  gCpChar = nullptr;
  if (gBleClient == nullptr) {
    return;
  }
  if (gBleClient->isConnected()) {
    gBleClient->disconnect();
  }
  NimBLEDevice::deleteClient(gBleClient);
  gBleClient = nullptr;
}

bool connectToPeer() {
  if (gBleClient == nullptr) {
    gBleClient = NimBLEDevice::createClient();
    gBleClient->setClientCallbacks(new ClientCallbacks(), false);
    gBleClient->setConnectTimeout(3000); // ms — keep direct-reconnect loops responsive
  }
  Serial.printf("DEBUG: FTMS connectToPeer %s\n", gPeerAddr.toString().c_str());
  if (!gBleClient->connect(gPeerAddr)) {
    Serial.println("DEBUG: FTMS connect failed");
    abandonBleClient();
    gLink = FtmsLinkState::Lost;
    return false;
  }
  Serial.println("DEBUG: FTMS BLE connected");

  NimBLERemoteService* svc = gBleClient->getService(NimBLEUUID(FTMS_SERVICE_UUID));
  if (svc == nullptr) {
    Serial.println("DEBUG: FTMS service 0x1826 missing");
    abandonBleClient();
    gLink = FtmsLinkState::Lost;
    return false;
  }

  NimBLERemoteCharacteristic* feat = svc->getCharacteristic(NimBLEUUID(FTMS_FEATURE_UUID));
  if (feat != nullptr && feat->canRead()) {
    std::string v = feat->readValue();
    applyFeatureBytes(reinterpret_cast<const uint8_t*>(v.data()), v.size());
  }

  gBikeChar = svc->getCharacteristic(NimBLEUUID(FTMS_INDOOR_BIKE_DATA_UUID));
  if (gBikeChar == nullptr || !gBikeChar->canNotify()) {
    Serial.println("DEBUG: FTMS IBD notify char missing");
    abandonBleClient();
    gLink = FtmsLinkState::Lost;
    return false;
  }
  if (!gBikeChar->subscribe(true, onNotify)) {
    Serial.println("DEBUG: FTMS IBD subscribe failed");
    abandonBleClient();
    gLink = FtmsLinkState::Lost;
    return false;
  }

  gCpChar = svc->getCharacteristic(NimBLEUUID(FTMS_CONTROL_POINT_UUID));
  gWantControl = true;
  gLink = FtmsLinkState::Connected;
  gDiscoveryDirty = true;
  return true;
}

void startScan(uint32_t durationMs) {
  if (gScanning) {
    return;
  }
  NimBLEScan* scan = NimBLEDevice::getScan();
  // wantDuplicates=true + clearResults: after peer reboot the same MAC must
  // fire onResult again (default duplicate filter silently drops it).
  scan->setScanCallbacks(&gScanCallbacks, true);
  scan->setDuplicateFilter(false);
  scan->clearResults();
  scan->setInterval(45);
  scan->setWindow(30);
  scan->setActiveScan(true);
  scan->setScanResponseTimeout(1000);
  if (!scan->start(durationMs, false, true)) {
    Serial.println("DEBUG: FTMS scan start FAILED");
    gScanning = false;
    return;
  }
  gScanning = true;
  gLastScanStartMs = millis();
  if (!gListScanMode) {
    gLink = FtmsLinkState::Scanning;
    Serial.printf("DEBUG: FTMS scan start (%lu ms) bound=%s name='%s'\n",
                  static_cast<unsigned long>(durationMs),
                  gBoundMac[0] ? gBoundMac : "(none)",
                  gBoundName);
  }
}

bool tryDirectConnectBound() {
  if (gBoundMac[0] == '\0' || gAutoConnectPaused || gListScanMode) {
    return false;
  }
  if (gScanning) {
    NimBLEDevice::getScan()->stop();
    gScanning = false;
  }
  abandonBleClient();

  uint8_t types[4];
  int n = 0;
  auto pushType = [&](uint8_t t) {
    for (int i = 0; i < n; i++) {
      if (types[i] == t) {
        return;
      }
    }
    if (n < 4) {
      types[n++] = t;
    }
  };
  if (gPeerAddrValid) {
    Serial.printf("DEBUG: FTMS direct connect last addr %s type=%u\n",
                  gPeerAddr.toString().c_str(),
                  static_cast<unsigned>(gPeerAddr.getType()));
    if (connectToPeer()) {
      gLostStackRestartDone = false;
      gLostSinceMs = 0;
      return true;
    }
    abandonBleClient();
  }
  pushType(gBoundAddrType);
  pushType(BLE_ADDR_PUBLIC);
  pushType(BLE_ADDR_RANDOM);
  for (int i = 0; i < n; i++) {
    gPeerAddr = NimBLEAddress(std::string(gBoundMac), types[i]);
    gPeerAddrValid = true;
    Serial.printf("DEBUG: FTMS direct connect %s type=%u\n",
                  gBoundMac,
                  static_cast<unsigned>(types[i]));
    if (connectToPeer()) {
      if (gBoundAddrType != types[i]) {
        gBoundAddrType = types[i];
        gBoundPeerDirty = true;
      }
      gLostStackRestartDone = false;
      gLostSinceMs = 0;
      return true;
    }
    abandonBleClient();
  }
  return false;
}

bool writeControlPoint(const uint8_t* data, size_t len) {
  if (gCpChar == nullptr || !gCpChar->canWrite()) {
    return false;
  }
  return gCpChar->writeValue(data, len, true);
}

void requestControlIfNeeded() {
  if (!gWantControl || gCpChar == nullptr) {
    return;
  }
  const uint8_t opc = kOpcRequestControl;
  if (writeControlPoint(&opc, 1)) {
    gWantControl = false;
  }
}

void pushTargetToTrainer() {
  if (gLink != FtmsLinkState::Connected || gCpChar == nullptr) {
    return;
  }
  const uint32_t now = millis();
  if ((now - gLastControlMs) < 200) {
    return;
  }
  gLastControlMs = now;
  requestControlIfNeeded();

  if (gMode == FtmsControlMode::Power) {
    if (!gCaps.targetPower && gCaps.valid) {
      return;
    }
    uint8_t buf[3];
    buf[0] = kOpcSetTargetPower;
    const int16_t w = static_cast<int16_t>(lroundf(gTargetPowerW));
    buf[1] = static_cast<uint8_t>(w & 0xFF);
    buf[2] = static_cast<uint8_t>((static_cast<uint16_t>(w) >> 8) & 0xFF);
    writeControlPoint(buf, sizeof(buf));
  } else {
    if (!gCaps.targetInclination && gCaps.valid) {
      return;
    }
    uint8_t buf[3];
    buf[0] = kOpcSetTargetInclination;
    const int16_t raw = static_cast<int16_t>(lroundf(gTargetGradePct * 10.0f));
    buf[1] = static_cast<uint8_t>(raw & 0xFF);
    buf[2] = static_cast<uint8_t>((static_cast<uint16_t>(raw) >> 8) & 0xFF);
    writeControlPoint(buf, sizeof(buf));
  }
}

bool canAutoScan() {
  return gRuntimeEnabled && !gAutoConnectPaused && !gListScanMode
      && (gBoundMac[0] != '\0' || gBoundName[0] != '\0');
}

#endif  // ENABLE_FTMS

}  // namespace

bool ftmsParseIndoorBikeData(const uint8_t* data, size_t len, FtmsSample* out) {
  if (data == nullptr || out == nullptr || len < 2) {
    return false;
  }
  const uint16_t flags = readLe16(data);
  size_t idx = 2;
  FtmsSample s;
  s.valid = true;
  s.updatedMs = millis();

  const bool moreData = (flags & 0x0001) != 0;
  if (!moreData) {
    if (idx + 2 > len) {
      return false;
    }
    s.speedKmh = static_cast<float>(readLe16(data + idx)) * 0.01f;
    idx += 2;
  }
  if (flags & 0x0002) {
    if (idx + 2 > len) {
      return false;
    }
    idx += 2;
  }
  if (flags & 0x0004) {
    if (idx + 2 > len) {
      return false;
    }
    s.cadenceRpm = static_cast<float>(readLe16(data + idx)) * 0.5f;
    idx += 2;
  }
  if (flags & 0x0008) {
    if (idx + 2 > len) {
      return false;
    }
    idx += 2;
  }
  if (flags & 0x0010) {
    if (idx + 3 > len) {
      return false;
    }
    idx += 3;
  }
  if (flags & 0x0020) {
    if (idx + 2 > len) {
      return false;
    }
    idx += 2;
  }
  if (flags & 0x0040) {
    if (idx + 2 > len) {
      return false;
    }
    s.powerW = static_cast<float>(readLe16s(data + idx));
    idx += 2;
  }

  *out = s;
  return true;
}

bool ftmsSampleFresh(const FtmsSample& s, uint32_t nowMs, uint32_t staleMs) {
  if (!s.valid || s.updatedMs == 0) {
    return false;
  }
  return (nowMs - s.updatedMs) <= staleMs;
}

void ftmsSetRuntimeEnabled(bool enabled) {
  const bool was = gRuntimeEnabled;
  gRuntimeEnabled = enabled;
  if (!enabled) {
    gActive = false;
    gLink = FtmsLinkState::Off;
#ifdef ENABLE_FTMS
    if (gBleClient != nullptr && gBleClient->isConnected()) {
      gBleClient->disconnect();
    }
    if (gScanning) {
      NimBLEDevice::getScan()->stop();
      gScanning = false;
    }
    gListScanMode = false;
#endif
    return;
  }
#ifdef ENABLE_FTMS
  if (!was) {
    ensureBleStack();
    if (canAutoScan()) {
      startScan(5 * 1000);
    }
  }
#else
  (void)was;
#endif
}

bool ftmsRuntimeEnabled() {
  return gRuntimeEnabled;
}

void ftmsSetBleNameFilter(const char* nameOrEmpty) {
  if (nameOrEmpty == nullptr || nameOrEmpty[0] == '\0') {
    gNameFilter[0] = '\0';
    return;
  }
  strncpy(gNameFilter, nameOrEmpty, sizeof(gNameFilter) - 1);
  gNameFilter[sizeof(gNameFilter) - 1] = '\0';
}

void ftmsSetBoundPeer(const char* macOrEmpty, const char* nameOrEmpty) {
  if (macOrEmpty == nullptr || macOrEmpty[0] == '\0') {
    gBoundMac[0] = '\0';
  } else {
    strncpy(gBoundMac, macOrEmpty, sizeof(gBoundMac) - 1);
    gBoundMac[sizeof(gBoundMac) - 1] = '\0';
    normalizeMacInPlace(gBoundMac, sizeof(gBoundMac));
  }
  if (nameOrEmpty == nullptr || nameOrEmpty[0] == '\0') {
    gBoundName[0] = '\0';
  } else {
    strncpy(gBoundName, nameOrEmpty, sizeof(gBoundName) - 1);
    gBoundName[sizeof(gBoundName) - 1] = '\0';
  }
}

void ftmsSetBoundAddrType(uint8_t addrType) {
#ifdef ENABLE_FTMS
  gBoundAddrType = addrType;
#else
  (void)addrType;
#endif
}

void ftmsClearBoundPeer() {
  gBoundMac[0] = '\0';
  gBoundName[0] = '\0';
#ifdef ENABLE_FTMS
  gBoundAddrType = BLE_ADDR_PUBLIC;
  gPeerAddrValid = false;
  gBoundPeerDirty = false;
  gDoConnect = false;
  if (gBleClient != nullptr && gBleClient->isConnected()) {
    gBleClient->disconnect();
  }
  gActive = false;
  gLink = gRuntimeEnabled ? FtmsLinkState::Lost : FtmsLinkState::Off;
#endif
}

const char* ftmsBoundMac() {
  return gBoundMac;
}

const char* ftmsBoundName() {
  return gBoundName;
}

uint8_t ftmsBoundAddrType() {
#ifdef ENABLE_FTMS
  return gBoundAddrType;
#else
  return 0;
#endif
}

bool ftmsTakeBoundPeerDirty() {
#ifdef ENABLE_FTMS
  if (!gBoundPeerDirty) {
    return false;
  }
  gBoundPeerDirty = false;
  return true;
#else
  return false;
#endif
}

void ftmsSetAutoConnectPaused(bool paused) {
  gAutoConnectPaused = paused;
#ifdef ENABLE_FTMS
  if (paused) {
    gDoConnect = false;
    if (gScanning && !gListScanMode) {
      NimBLEDevice::getScan()->stop();
      gScanning = false;
    }
  }
#endif
}

bool ftmsAutoConnectPaused() {
  return gAutoConnectPaused;
}

void ftmsScanStart(uint32_t durationMs) {
#ifdef ENABLE_FTMS
  ensureBleStack();
  if (gBleClient != nullptr && gBleClient->isConnected()) {
    gBleClient->disconnect();
  }
  if (gScanning) {
    NimBLEDevice::getScan()->stop();
    gScanning = false;
  }
  gScanHitCount = 0;
  memset(gScanHits, 0, sizeof(gScanHits));
  gListScanMode = true;
  gDoConnect = false;
  const uint32_t dur = durationMs == 0 ? 4000 : durationMs;
  gListScanUntilMs = millis() + dur + 500;
  startScan(dur);
#else
  (void)durationMs;
  gScanHitCount = 0;
#endif
}

bool ftmsScanBusy() {
#ifdef ENABLE_FTMS
  if (!gListScanMode) {
    return false;
  }
  if (gScanning) {
    if (millis() >= gListScanUntilMs) {
      NimBLEDevice::getScan()->stop();
      gScanning = false;
      gListScanMode = false;
      return false;
    }
    return true;
  }
  gListScanMode = false;
  return false;
#else
  return false;
#endif
}

size_t ftmsScanHitCount() {
  return gScanHitCount;
}

FtmsScanHit ftmsScanHitAt(size_t index) {
  if (index >= gScanHitCount) {
    return FtmsScanHit{};
  }
  return gScanHits[index];
}

FtmsLinkState ftmsLinkState() {
  if (!gRuntimeEnabled) {
    return FtmsLinkState::Off;
  }
  return gLink;
}

FtmsControlMode ftmsControlMode() {
  return gMode;
}

void ftmsToggleControlMode() {
  gMode = (gMode == FtmsControlMode::Power) ? FtmsControlMode::Grade : FtmsControlMode::Power;
#ifdef ENABLE_FTMS
  pushTargetToTrainer();
#endif
}

float ftmsTargetPowerW() {
  return gTargetPowerW;
}

float ftmsTargetGradePct() {
  return gTargetGradePct;
}

void ftmsSetTargetPowerW(float watts) {
  if (watts < 0.0f) {
    watts = 0.0f;
  }
  if (watts > 2000.0f) {
    watts = 2000.0f;
  }
  gTargetPowerW = watts;
#ifdef ENABLE_FTMS
  pushTargetToTrainer();
#endif
}

void ftmsNudgeTarget(int direction) {
  const int dir = (direction >= 0) ? 1 : -1;
  if (gMode == FtmsControlMode::Power) {
    gTargetPowerW += static_cast<float>(dir) * kPowerStepW;
    if (gTargetPowerW < 0.0f) {
      gTargetPowerW = 0.0f;
    }
    if (gTargetPowerW > 2000.0f) {
      gTargetPowerW = 2000.0f;
    }
  } else {
    gTargetGradePct += static_cast<float>(dir) * kGradeStepPct;
    if (gTargetGradePct < -10.0f) {
      gTargetGradePct = -10.0f;
    }
    if (gTargetGradePct > 20.0f) {
      gTargetGradePct = 20.0f;
    }
  }
#ifdef ENABLE_FTMS
  pushTargetToTrainer();
#endif
}

bool ftmsCurrentModeSupported() {
  if (!gCaps.valid) {
    return true;
  }
  if (gMode == FtmsControlMode::Power) {
    return gCaps.targetPower;
  }
  return gCaps.targetInclination;
}

FtmsCapabilities ftmsCapabilities() {
  return gCaps;
}

bool ftmsTakeDiscoveryDirty() {
  if (!gDiscoveryDirty) {
    return false;
  }
  gDiscoveryDirty = false;
  return true;
}

float ftmsIntegrateDistanceMm(float speedKmh, uint32_t dtMs) {
  if (dtMs == 0 || speedKmh <= 0.0f) {
    return 0.0f;
  }
  return speedKmh * static_cast<float>(dtMs) / 3.6f;
}

void ftmsRestartBleStack(const char* reason) {
#ifdef ENABLE_FTMS
  if (!gRuntimeEnabled) {
    return;
  }
  Serial.printf("DEBUG: FTMS BLE stack restart (%s)\n", reason != nullptr ? reason : "");
  gDoConnect = false;
  gScanning = false;
  gListScanMode = false;
  gActive = false;
  gBikeChar = nullptr;
  gCpChar = nullptr;
  if (gBleClient != nullptr) {
    if (gBleClient->isConnected()) {
      gBleClient->disconnect();
    }
    NimBLEDevice::deleteClient(gBleClient);
    gBleClient = nullptr;
  }
  if (gBleInited) {
    NimBLEDevice::deinit(true);
    gBleInited = false;
  }
  gLink = FtmsLinkState::Lost;
  ensureBleStack();
  if (canAutoScan()) {
    startScan(5 * 1000);
  }
#else
  (void)reason;
#endif
}

void ftmsClientBegin() {
  gActive = false;
  gLast = FtmsSample{};
  gCaps = FtmsCapabilities{};
  sharedStateBegin();

#ifdef ENABLE_FTMS
  if (gRuntimeEnabled && canAutoScan()) {
    ensureBleStack();
    startScan(5 * 1000);
  } else if (gRuntimeEnabled) {
    ensureBleStack();
  }
#endif
}

void ftmsClientLoop() {
  if (!gRuntimeEnabled) {
    if (gActive) {
      gActive = false;
    }
    SharedTelemetry t = sharedStateRead();
    t.ftmsActive = false;
    sharedStateWrite(t);
    return;
  }

#ifdef ENABLE_FTMS
  if (gClientCleanupPending) {
    gClientCleanupPending = false;
    abandonBleClient();
  }

  if (gListScanMode) {
    if (millis() >= gListScanUntilMs && gScanning) {
      NimBLEDevice::getScan()->stop();
      gScanning = false;
      gListScanMode = false;
    }
  } else if (!gAutoConnectPaused) {
    if (gDoConnect) {
      gDoConnect = false;
      if (!connectToPeer()) {
        if (canAutoScan()) {
          startScan(5 * 1000);
        }
      }
    }

    const bool havePeer = gBoundMac[0] != '\0' || gBoundName[0] != '\0';
    if (!havePeer) {
      // No pairing — do not first-match any FTMS advertiser.
    } else if (gLink == FtmsLinkState::Connected) {
      if (gBleClient == nullptr || !gBleClient->isConnected()) {
        // Peer gone without callback, or cleanup already ran — force rescan.
        gLink = FtmsLinkState::Lost;
        gActive = false;
        abandonBleClient();
        gLostSinceMs = millis();
        gLostStackRestartDone = false;
        gLastScanStartMs = 0;
        gLastDirectConnectMs = 0;
      }
    } else if (gLink == FtmsLinkState::Lost || gLink == FtmsLinkState::Scanning || gLink == FtmsLinkState::Off) {
      const uint32_t now = millis();
      if (gLostSinceMs == 0) {
        gLostSinceMs = now;
      }
      // Direct connect interleaved with scan — works when advert is sparse after reboot.
      if (gBoundMac[0] != '\0' && (now - gLastDirectConnectMs) > 3500) {
        gLastDirectConnectMs = now;
        if (tryDirectConnectBound()) {
          // connected
        } else if (!gScanning) {
          startScan(5 * 1000);
        }
      } else if (!gScanning && (now - gLastScanStartMs) > 1000) {
        startScan(5 * 1000);
      }
      if (gScanning && (now - gLastScanStartMs) > 6000) {
        NimBLEDevice::getScan()->stop();
        gScanning = false;
        gLink = FtmsLinkState::Lost;
        if ((now - gLastScanMissLogMs) > 5000) {
          gLastScanMissLogMs = now;
          Serial.printf("DEBUG: FTMS scan window ended, still looking for mac=%s name='%s'\n",
                        gBoundMac[0] ? gBoundMac : "(none)",
                        gBoundName);
        }
      }
      if (!gLostStackRestartDone && gLostSinceMs > 0 && (now - gLostSinceMs) > 12000) {
        gLostStackRestartDone = true;
        ftmsRestartBleStack("peer_lost_12s");
        gLostSinceMs = now;
        gLastDirectConnectMs = 0;
      }
    }
  }

  // Stale Indoor Bike Data ≠ link lost: keep Connected while BLE is up so OLED
  // stays on FTMS W:… / %:… instead of FTMS ? when the rider pauses.
  if (!ftmsSampleFresh(gLast, millis(), 2000)) {
    gActive = false;
    if (gLink == FtmsLinkState::Connected) {
      if (gBleClient == nullptr || !gBleClient->isConnected()) {
        gLink = FtmsLinkState::Lost;
      }
    }
  }
#else
  (void)0;
#endif

  SharedTelemetry t = sharedStateRead();
  t.ftmsActive = ftmsClientActive();
  t.ftmsSpeedKmh = gLast.speedKmh;
  t.ftmsPowerW = gLast.powerW;
  t.ftmsCadenceRpm = gLast.cadenceRpm;
  sharedStateWrite(t);
}

FtmsSample ftmsClientLastSample() {
  return gLast;
}

bool ftmsClientActive() {
  return gRuntimeEnabled && gActive && ftmsSampleFresh(gLast, millis(), 2000);
}
