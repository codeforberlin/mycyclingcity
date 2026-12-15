/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * BMI270 handlebar steering (gyro Z → leaky integrated degrees).
 */

#ifndef IMU_BMI270_H
#define IMU_BMI270_H

#include <Arduino.h>

#ifdef ENABLE_BMI270

/** Probe I2C and start the IMU. Returns true if the sensor responded. */
bool imuBegin(int sdaPin, int sclPin);

/** Integrate gyro Z since last call; pass elapsed seconds (clamped internally). */
void imuUpdate(float dtSec);

/** Current steering estimate in degrees (negative = left, positive = right). */
float imuSteeringDeg();

/** Reset integrated steering angle to zero (handlebar straight reference). */
void imuZeroSteering();

/** True after a successful imuBegin(). */
bool imuOk();

#else

inline bool imuBegin(int /*sdaPin*/, int /*sclPin*/) { return false; }
inline void imuUpdate(float /*dtSec*/) {}
inline float imuSteeringDeg() { return 0.0f; }
inline void imuZeroSteering() {}
inline bool imuOk() { return false; }

#endif

#endif
