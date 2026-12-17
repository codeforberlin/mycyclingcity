/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "ftms_client.h"

#include "shared_state.h"

namespace {

FtmsSample gLast;
bool gActive = false;

uint16_t readLe16(const uint8_t* p) {
  return static_cast<uint16_t>(p[0] | (static_cast<uint16_t>(p[1]) << 8));
}

int16_t readLe16s(const uint8_t* p) {
  return static_cast<int16_t>(readLe16(p));
}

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

  // Bit0 more data; Bit1 average speed; Bit2 cadence; …
  // Instantaneous Speed present when bit0 == 0 (mandatory when more-data clear).
  const bool moreData = (flags & 0x0001) != 0;
  if (!moreData) {
    if (idx + 2 > len) {
      return false;
    }
    // Unit: 0.01 km/h
    s.speedKmh = static_cast<float>(readLe16(data + idx)) * 0.01f;
    idx += 2;
  }
  if (flags & 0x0002) {  // Average Speed
    if (idx + 2 > len) {
      return false;
    }
    idx += 2;
  }
  if (flags & 0x0004) {  // Instantaneous Cadence (0.5 rpm)
    if (idx + 2 > len) {
      return false;
    }
    s.cadenceRpm = static_cast<float>(readLe16(data + idx)) * 0.5f;
    idx += 2;
  }
  if (flags & 0x0008) {  // Average Cadence
    if (idx + 2 > len) {
      return false;
    }
    idx += 2;
  }
  if (flags & 0x0010) {  // Total Distance
    if (idx + 3 > len) {
      return false;
    }
    idx += 3;
  }
  if (flags & 0x0020) {  // Resistance Level
    if (idx + 2 > len) {
      return false;
    }
    idx += 2;
  }
  if (flags & 0x0040) {  // Instantaneous Power (W)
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

void ftmsClientBegin() {
  gActive = false;
  gLast = FtmsSample{};
  sharedStateBegin();
  // ENABLE_FTMS: NimBLE scan/connect would start here. Stub keeps RAM free.
#ifdef ENABLE_FTMS
#warning "ENABLE_FTMS set but NimBLE client not linked yet — stub only"
#endif
}

void ftmsClientLoop() {
  // Stub: no BLE stack. When ENABLE_FTMS lands, parse notifications → gLast,
  // mark gActive, and mirror into SharedTelemetry (speed fallback vs tacho).
  if (!gActive) {
    return;
  }
  SharedTelemetry t = sharedStateRead();
  t.ftmsActive = ftmsSampleFresh(gLast, millis(), 2000);
  t.ftmsSpeedKmh = gLast.speedKmh;
  t.ftmsPowerW = gLast.powerW;
  t.ftmsCadenceRpm = gLast.cadenceRpm;
  sharedStateWrite(t);
}

FtmsSample ftmsClientLastSample() {
  return gLast;
}

bool ftmsClientActive() {
  return gActive && ftmsSampleFresh(gLast, millis(), 2000);
}
