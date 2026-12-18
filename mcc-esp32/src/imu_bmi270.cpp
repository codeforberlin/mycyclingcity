/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "imu_bmi270.h"

#ifdef ENABLE_BMI270

#include "i2c_bus.h"
#include "shared_state.h"

#include <Wire.h>
#include <SparkFun_BMI270_Arduino_Library.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>
#include <math.h>

extern bool debugEnabled;

namespace {

BMI270 gImu;
bool gOk = false;
float gSteeringRawDeg = 0.0f;   // integrator
float gSteeringDeg = 0.0f;      // hysteretic published angle
float gSteerNorm = 0.0f;
float gGyroBiasZ = 0.0f;
bool gInNull = true;            // hysteresis latch around 0°
volatile bool gCalibrating = false;
TaskHandle_t gImuTask = nullptr;
SemaphoreHandle_t gImuMutex = nullptr;

// Online bias: accumulate while rate-deadband quiet.
float gStillBiasSum = 0.0f;
int gStillBiasCount = 0;
unsigned long gStillSinceMs = 0;

// Horizontal PCB under D1 Mini: yaw ≈ sensor Z (dps).
constexpr float kGyroAxisSign = 1.0f;
constexpr float kSteerGain = 1.0f;
// Soft return-to-zero when nearly still (keeps look-around without pedaling).
constexpr float kLeakPerSec = 0.12f;
constexpr float kStillGyroDps = 2.8f;
// Do not integrate sensor noise / residual bias below this rate.
constexpr float kRateDeadbandDps = 1.8f;
// Hysteresis on published angle (enter/leave null).
constexpr float kNullEnterDeg = 2.0f;
constexpr float kNullExitDeg = 3.5f;
constexpr float kMaxSteeringDeg = 60.0f;
constexpr float kMinDt = 0.001f;
constexpr float kMaxDt = 0.05f;
constexpr float kExpo = 1.6f;
constexpr int kBiasSamples = 50;
constexpr int kBiasRetareSamples = 50;
constexpr uint32_t kOnlineBiasQuietMs = 1000;
constexpr float kOnlineBiasAlpha = 0.02f;
constexpr TickType_t kImuPeriodTicks = pdMS_TO_TICKS(5);  // 200 Hz

float clampf(float v, float lo, float hi) {
  if (v < lo) {
    return lo;
  }
  if (v > hi) {
    return hi;
  }
  return v;
}

float applyExpoNorm(float deg) {
  const float n = clampf(deg / kMaxSteeringDeg, -1.0f, 1.0f);
  const float a = fabsf(n);
  if (a < 1e-6f) {
    return 0.0f;
  }
  const float shaped = powf(a, kExpo);
  return (n < 0.0f) ? -shaped : shaped;
}

void ensureImuMutex() {
  if (gImuMutex == nullptr) {
    gImuMutex = xSemaphoreCreateMutex();
  }
}

bool lockImu(TickType_t ticks = pdMS_TO_TICKS(20)) {
  ensureImuMutex();
  if (gImuMutex == nullptr) {
    return true;
  }
  return xSemaphoreTake(gImuMutex, ticks) == pdTRUE;
}

void unlockImu() {
  if (gImuMutex != nullptr) {
    xSemaphoreGive(gImuMutex);
  }
}

void applyHysteresis() {
  const float mag = fabsf(gSteeringRawDeg);
  if (gInNull) {
    if (mag > kNullExitDeg) {
      gInNull = false;
      gSteeringDeg = gSteeringRawDeg;
    } else {
      gSteeringDeg = 0.0f;
    }
  } else {
    if (mag < kNullEnterDeg) {
      gInNull = true;
      gSteeringDeg = 0.0f;
      // Snap integrator toward zero so re-exit needs a real turn.
      gSteeringRawDeg = 0.0f;
    } else {
      gSteeringDeg = gSteeringRawDeg;
    }
  }
  gSteerNorm = applyExpoNorm(gSteeringDeg);
}

bool sampleGyroZ(float* outSignedDps) {
  if (!i2cBusLock(pdMS_TO_TICKS(20))) {
    return false;
  }
  i2cBusSetClock(100000);
  const int8_t rc = gImu.getSensorData();
  i2cBusUnlock();
  if (rc != BMI2_OK) {
    return false;
  }
  *outSignedDps = gImu.data.gyroZ * kGyroAxisSign;
  return true;
}

void calibrateGyroBiasSamples(int samples) {
  if (!gOk) {
    return;
  }
  float sum = 0.0f;
  int n = 0;
  for (int i = 0; i < samples; i++) {
    float z = 0.0f;
    if (sampleGyroZ(&z)) {
      sum += z;
      n++;
    }
    delay(5);
  }
  gGyroBiasZ = (n > 0) ? (sum / static_cast<float>(n)) : 0.0f;
  gStillBiasSum = 0.0f;
  gStillBiasCount = 0;
  gStillSinceMs = 0;
  if (debugEnabled) {
    Serial.printf("DEBUG: BMI270 gyro Z bias=%.3f dps (n=%d)\n", gGyroBiasZ, n);
  }
}

void publishSharedSteer() {
  SharedTelemetry t = sharedStateRead();
  t.steeringDeg = gSteeringDeg;
  t.steerNorm = gSteerNorm;
  t.imuOk = gOk;
  t.updatedMs = millis();
  sharedStateWrite(t);
}

void imuUpdateLocked(float dtSec) {
  if (!gOk || gCalibrating) {
    return;
  }
  float dt = clampf(dtSec, kMinDt, kMaxDt);
  float zSigned = 0.0f;
  if (!sampleGyroZ(&zSigned)) {
    return;
  }

  const float gzRaw = zSigned - gGyroBiasZ;
  const float absGz = fabsf(gzRaw);

  // Rate deadband: ignore noise / residual bias.
  if (absGz >= kRateDeadbandDps) {
    gSteeringRawDeg += gzRaw * kSteerGain * dt;
    gStillBiasSum = 0.0f;
    gStillBiasCount = 0;
    gStillSinceMs = 0;
  } else {
    // Quiet: soft leak + optional slow bias track.
    if (absGz < kStillGyroDps) {
      const float leak = clampf(kLeakPerSec * dt, 0.0f, 0.5f);
      gSteeringRawDeg *= (1.0f - leak);
    }
    const unsigned long nowMs = millis();
    if (gStillSinceMs == 0) {
      gStillSinceMs = nowMs;
    }
    gStillBiasSum += zSigned;
    gStillBiasCount++;
    if ((nowMs - gStillSinceMs) >= kOnlineBiasQuietMs && gStillBiasCount >= 40) {
      const float mean = gStillBiasSum / static_cast<float>(gStillBiasCount);
      gGyroBiasZ = (1.0f - kOnlineBiasAlpha) * gGyroBiasZ + kOnlineBiasAlpha * mean;
      gStillBiasSum = 0.0f;
      gStillBiasCount = 0;
      gStillSinceMs = nowMs;
    }
  }

  gSteeringRawDeg = clampf(gSteeringRawDeg, -kMaxSteeringDeg, kMaxSteeringDeg);
  applyHysteresis();
}

void imuTaskFn(void* /*arg*/) {
  TickType_t lastWake = xTaskGetTickCount();
  unsigned long lastMs = millis();
  for (;;) {
    const unsigned long nowMs = millis();
    float dt = 0.005f;
    if (lastMs > 0) {
      dt = (nowMs - lastMs) / 1000.0f;
    }
    lastMs = nowMs;
    if (lockImu()) {
      imuUpdateLocked(dt);
      publishSharedSteer();
      unlockImu();
    }
    vTaskDelayUntil(&lastWake, kImuPeriodTicks);
  }
}

}  // namespace

bool imuBegin(int sdaPin, int sclPin) {
  ensureImuMutex();
  sharedStateBegin();
  gOk = false;
  gSteeringRawDeg = 0.0f;
  gSteeringDeg = 0.0f;
  gSteerNorm = 0.0f;
  gGyroBiasZ = 0.0f;
  gInNull = true;
  gStillBiasSum = 0.0f;
  gStillBiasCount = 0;
  gStillSinceMs = 0;

  i2cBusBegin(sdaPin, sclPin, 100000);
  delay(20);

  bool found = false;
  for (int attempt = 0; attempt < 2 && !found; attempt++) {
    if (attempt > 0) {
      delay(30);
      i2cBusBegin(sdaPin, sclPin, 100000);
    }
    if (!i2cBusLock(pdMS_TO_TICKS(100))) {
      continue;
    }
    i2cBusSetClock(100000);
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
    i2cBusUnlock();
  }
  if (!found) {
    if (debugEnabled) {
      Serial.println("WARN: BMI270 not found on I2C (0x68/0x69)");
    }
    // Failed ACK clocks can leave SDA stuck; recover so shared OLED stays usable.
    i2cBusRecover(sdaPin, sclPin, 100000);
    return false;
  }

  gOk = true;
  calibrateGyroBiasSamples(kBiasSamples);
  applyHysteresis();
  return true;
}

void imuTaskStart() {
  if (!gOk || gImuTask != nullptr) {
    return;
  }
  const BaseType_t ok = xTaskCreatePinnedToCore(
      imuTaskFn,
      "mcc_imu",
      3072,
      nullptr,
      2,
      &gImuTask,
      0);
  if (debugEnabled) {
    Serial.printf("DEBUG: IMU task start %s (200 Hz, core 0)\n", ok == pdPASS ? "ok" : "FAILED");
  }
}

void imuUpdate(float dtSec) {
  if (!lockImu()) {
    return;
  }
  imuUpdateLocked(dtSec);
  unlockImu();
}

float imuSteeringDeg() {
  float v = 0.0f;
  if (lockImu(pdMS_TO_TICKS(5))) {
    v = gOk ? gSteeringDeg : 0.0f;
    unlockImu();
  }
  return v;
}

float imuSteerNorm() {
  float v = 0.0f;
  if (lockImu(pdMS_TO_TICKS(5))) {
    v = gOk ? gSteerNorm : 0.0f;
    unlockImu();
  }
  return v;
}

void imuZeroSteering() {
  // Pedal-null: pause integration, re-estimate bias (bar held straight), tare.
  if (!lockImu(pdMS_TO_TICKS(200))) {
    return;
  }
  gCalibrating = true;
  unlockImu();

  if (gOk) {
    calibrateGyroBiasSamples(kBiasRetareSamples);
  }

  if (!lockImu()) {
    gCalibrating = false;
    return;
  }
  gSteeringRawDeg = 0.0f;
  gSteeringDeg = 0.0f;
  gSteerNorm = 0.0f;
  gInNull = true;
  gStillBiasSum = 0.0f;
  gStillBiasCount = 0;
  gStillSinceMs = 0;
  gCalibrating = false;
  unlockImu();
  publishSharedSteer();
  if (debugEnabled) {
    Serial.println("DEBUG: IMU zero + bias retare done");
  }
}

bool imuOk() {
  return gOk;
}

#endif
