/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Thin PCNT wrapper for pulse tacho (hardware counter + filter).
 */

#ifndef TACHO_SENSOR_H
#define TACHO_SENSOR_H

#include <Arduino.h>
#include "driver/pcnt.h"

struct TachoSensor {
  pcnt_unit_t unit = PCNT_UNIT_0;
  int pulsePin = -1;

  bool begin(int gpioPin, pcnt_unit_t pcntUnit = PCNT_UNIT_0);
  int16_t readCount() const;
  void clear();
};

#endif
