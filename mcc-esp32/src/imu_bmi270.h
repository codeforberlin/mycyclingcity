/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * BMI270 handlebar steering (gyro Z → bias/tare/expo → degrees + [-1,1]).
 */

#ifndef IMU_BMI270_H
#define IMU_BMI270_H

#include <Arduino.h>

#ifdef ENABLE_BMI270

/** Probe I2C and start the IMU. Returns true if the sensor responded. */
bool imuBegin(int sdaPin, int sclPin);

/**
 * Start FreeRTOS IMU sample task on Core 1 (100–200 Hz).
 * Safe to call once after successful imuBegin(); no-op if already running.
 */
void imuTaskStart();

/** Integrate gyro Z since last call; pass elapsed seconds (clamped internally). */
void imuUpdate(float dtSec);

/** Current steering estimate in degrees (negative = left, positive = right). */
float imuSteeringDeg();

/** Expo-mapped steer in [-1, 1] (compatible parallel field for clients). */
float imuSteerNorm();

/**
 * Pedal / session tare: re-estimate gyro Z bias (board held still), then zero
 * integrated angle and enter null hysteresis.
 */
void imuZeroSteering();

/** True after a successful imuBegin(). */
bool imuOk();

#else

inline bool imuBegin(int /*sdaPin*/, int /*sclPin*/) { return false; }
inline void imuTaskStart() {}
inline void imuUpdate(float /*dtSec*/) {}
inline float imuSteeringDeg() { return 0.0f; }
inline float imuSteerNorm() { return 0.0f; }
inline void imuZeroSteering() {}
inline bool imuOk() { return false; }

#endif

#endif
