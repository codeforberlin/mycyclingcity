/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Mutex-protected snapshot for IMU / tacho / FTMS → MQTT / OLED.
 */

#ifndef SHARED_STATE_H
#define SHARED_STATE_H

#include <Arduino.h>

struct SharedTelemetry {
  float speedKmh = 0.0f;
  float steeringDeg = 0.0f;
  float steerNorm = 0.0f;  // expo-mapped [-1, 1]
  bool imuOk = false;
  bool ftmsActive = false;
  float ftmsSpeedKmh = 0.0f;
  float ftmsPowerW = 0.0f;
  float ftmsCadenceRpm = 0.0f;
  uint32_t updatedMs = 0;
};

void sharedStateBegin();
void sharedStateWrite(const SharedTelemetry& in);
SharedTelemetry sharedStateRead();

#endif
