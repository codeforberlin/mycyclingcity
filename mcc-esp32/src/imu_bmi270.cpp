/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "imu_bmi270.h"

#ifdef ENABLE_BMI270

#include <Wire.h>
#include <SparkFun_BMI270_Arduino_Library.h>

namespace {

BMI270 gImu;
bool gOk = false;
float gSteeringDeg = 0.0f;

// Horizontal PCB under D1 Mini: yaw ≈ sensor Z (dps).
constexpr float kGyroAxisSign = 1.0f;
constexpr float kSteerGain = 1.0f;        // 1:1 deg with physical yaw (was 1.6 — overshoot + leak)
constexpr float kLeakPerSec = 0.25f;      // soft return-to-zero only while nearly still
constexpr float kStillGyroDps = 6.0f;     // below this: apply leak; above: hold integrated angle
constexpr float kDeadzoneDeg = 0.8f;
constexpr float kMaxSteeringDeg = 60.0f;  // allow full handlebar throw (~45°) without early clip
constexpr float kMinDt = 0.002f;
constexpr float kMaxDt = 0.1f;

float clampf(float v, float lo, float hi) {
  if (v < lo) {
    return lo;
  }
  if (v > hi) {
    return hi;
  }
  return v;
}

}  // namespace

bool imuBegin(int sdaPin, int sclPin) {
  gOk = false;
  gSteeringDeg = 0.0f;
  // Same bus as OLED (U8G2). Re-bind pins explicitly; do not leave Wire on defaults.
  // 100 kHz: SSD1306 + BMI270 on one bus is more reliable than 400 kHz.
  Wire.begin(sdaPin, sclPin);
  Wire.setClock(100000);
  delay(20);

  // Primary 0x68, alternate 0x69 (SDO). Retry once — OLED/U8G2 can leave the bus noisy.
  extern bool debugEnabled;
  bool found = false;
  for (int attempt = 0; attempt < 2 && !found; attempt++) {
    if (attempt > 0) {
      delay(30);
      Wire.begin(sdaPin, sclPin);
      Wire.setClock(100000);
    }
    if (gImu.beginI2C(BMI2_I2C_PRIM_ADDR) == BMI2_OK) {
      found = true;
      if (debugEnabled) {
        Serial.println("DEBUG: BMI270 ok at 0x68");
      }
    } else if (gImu.beginI2C(BMI2_I2C_SEC_ADDR) == BMI2_OK) {
      found = true;
      if (debugEnabled) {
        Serial.println("DEBUG: BMI270 ok at 0x69");
      }
    }
  }
  if (!found) {
    if (debugEnabled) {
      Serial.println("WARN: BMI270 not found on I2C (0x68/0x69)");
    }
    return false;
  }

  gOk = true;
  return true;
}

void imuUpdate(float dtSec) {
  if (!gOk) {
    return;
  }
  float dt = clampf(dtSec, kMinDt, kMaxDt);
  // U8G2 may bump the bus clock; keep BMI270 at 100 kHz before each read.
  Wire.setClock(100000);
  if (gImu.getSensorData() != BMI2_OK) {
    return;
  }

  // SparkFun reports gyro in deg/s.
  const float gzRaw = gImu.data.gyroZ * kGyroAxisSign;
  const float gz = gzRaw * kSteerGain;
  gSteeringDeg += gz * dt;
  // Leak only when the bar is nearly still — otherwise peak angles stay ~30°
  // short of a real 45° throw (leak fighting integration mid-turn).
  if (fabsf(gzRaw) < kStillGyroDps) {
    const float leak = clampf(kLeakPerSec * dt, 0.0f, 0.5f);
    gSteeringDeg *= (1.0f - leak);
  }
  gSteeringDeg = clampf(gSteeringDeg, -kMaxSteeringDeg, kMaxSteeringDeg);
  if (fabsf(gSteeringDeg) < kDeadzoneDeg) {
    gSteeringDeg = 0.0f;
  }
}

float imuSteeringDeg() {
  return gOk ? gSteeringDeg : 0.0f;
}

void imuZeroSteering() {
  gSteeringDeg = 0.0f;
}

bool imuOk() {
  return gOk;
}

#endif
