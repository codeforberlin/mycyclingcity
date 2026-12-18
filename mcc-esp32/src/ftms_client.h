/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * FTMS Indoor Bike Data (0x2AD2) client + Control Point (0x2AD9).
 * Full NimBLE scan/connect is behind ENABLE_FTMS (off by default).
 */

#ifndef FTMS_CLIENT_H
#define FTMS_CLIENT_H

#include <Arduino.h>
#include <stdint.h>

/** BLE UUID for FTMS service / characteristics. */
static constexpr uint16_t FTMS_SERVICE_UUID = 0x1826;
static constexpr uint16_t FTMS_FEATURE_UUID = 0x2ACC;
static constexpr uint16_t FTMS_INDOOR_BIKE_DATA_UUID = 0x2AD2;
static constexpr uint16_t FTMS_CONTROL_POINT_UUID = 0x2AD9;

static constexpr size_t FTMS_SCAN_MAX_HITS = 8;

enum class FtmsControlMode : uint8_t {
  Power = 0,
  Grade = 1,
};

enum class FtmsLinkState : uint8_t {
  Off = 0,
  Scanning = 1,
  Connected = 2,
  Lost = 3,
};

struct FtmsSample {
  bool valid = false;
  float speedKmh = 0.0f;
  float cadenceRpm = 0.0f;
  float powerW = 0.0f;
  uint32_t updatedMs = 0;
};

struct FtmsCapabilities {
  bool valid = false;
  bool hasCadence = false;
  bool hasPower = false;
  bool hasSpeed = true;
  bool targetPower = false;
  bool targetInclination = false;
  uint32_t machineFeatures = 0;
  uint32_t targetFeatures = 0;
  char bleName[32] = "";
  char bleMac[18] = "";
};

/** One FTMS advertiser seen during a pairing scan (config menu). */
struct FtmsScanHit {
  char name[32] = "";
  char mac[18] = "";
  int rssi = 0;
  /** NimBLE address type (BLE_ADDR_PUBLIC / RANDOM / …). */
  uint8_t addrType = 0;
};

/**
 * Parse FTMS Indoor Bike Data notification payload (little-endian flags).
 * Returns false if buffer too short or flags unsupported.
 */
bool ftmsParseIndoorBikeData(const uint8_t* data, size_t len, FtmsSample* out);

/** True when last sample is fresher than staleMs (default 2000). */
bool ftmsSampleFresh(const FtmsSample& s, uint32_t nowMs, uint32_t staleMs = 2000);

void ftmsClientBegin();
void ftmsClientLoop();
FtmsSample ftmsClientLastSample();
bool ftmsClientActive();

/**
 * Tear down and re-init NimBLE after SoftAP→STA / WiFi connect.
 * SoftAP pairing leaves the BLE stack in a state where scan still sees the
 * bound peer but GATT connect fails until a full restart (deep-sleep also
 * recovers). Call once WiFi STA is up, before relying on FTMS connection.
 */
void ftmsRestartBleStack(const char* reason);

/** Runtime enable from server config (NVS). Compile still needs ENABLE_FTMS. */
void ftmsSetRuntimeEnabled(bool enabled);
bool ftmsRuntimeEnabled();

void ftmsSetBleNameFilter(const char* nameOrEmpty);

/**
 * Bound peer MAC (runtime). Empty = no auto-connect.
 * Callers persist to NVS keys ftms_mac / ftms_bname.
 */
void ftmsSetBoundPeer(const char* macOrEmpty, const char* nameOrEmpty);
void ftmsSetBoundAddrType(uint8_t addrType);
void ftmsClearBoundPeer();
const char* ftmsBoundMac();
const char* ftmsBoundName();
uint8_t ftmsBoundAddrType();
/** True once when runtime rebinding updated MAC/type (persist to NVS). */
bool ftmsTakeBoundPeerDirty();

/**
 * When true, ftmsClientLoop will not auto-scan/connect (config SoftAP pairing).
 * Pairing scans via ftmsScanStart still work.
 */
void ftmsSetAutoConnectPaused(bool paused);
bool ftmsAutoConnectPaused();

/**
 * Start a list-only BLE scan (no connect). Blocks until duration ends when
 * used with ftmsScanBusy polling from the config HTTP handler.
 */
void ftmsScanStart(uint32_t durationMs);
bool ftmsScanBusy();
/** Number of unique FTMS hits from the last list scan (≤ FTMS_SCAN_MAX_HITS). */
size_t ftmsScanHitCount();
FtmsScanHit ftmsScanHitAt(size_t index);

FtmsLinkState ftmsLinkState();
FtmsControlMode ftmsControlMode();
void ftmsToggleControlMode();
float ftmsTargetPowerW();
float ftmsTargetGradePct();
/** Set power setpoint (clamped 0–2000 W); used after Admin/config fetch. */
void ftmsSetTargetPowerW(float watts);
/** direction: +1 increase, -1 decrease (Power ±5 W, Grade ±0.5 %). */
void ftmsNudgeTarget(int direction);
bool ftmsCurrentModeSupported();
FtmsCapabilities ftmsCapabilities();
bool ftmsTakeDiscoveryDirty();

/** Integrate Instant Speed over dtMs → millimetres. */
float ftmsIntegrateDistanceMm(float speedKmh, uint32_t dtMs);

#endif
