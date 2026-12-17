/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * FTMS Indoor Bike Data (0x2AD2) client stub + parser.
 * Full NimBLE scan/connect is behind ENABLE_FTMS (off by default).
 */

#ifndef FTMS_CLIENT_H
#define FTMS_CLIENT_H

#include <Arduino.h>
#include <stdint.h>

/** BLE UUID for FTMS Indoor Bike Data characteristic. */
static constexpr uint16_t FTMS_INDOOR_BIKE_DATA_UUID = 0x2AD2;

struct FtmsSample {
  bool valid = false;
  float speedKmh = 0.0f;
  float cadenceRpm = 0.0f;
  float powerW = 0.0f;
  uint32_t updatedMs = 0;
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

#endif
