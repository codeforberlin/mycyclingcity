/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "i2c_bus.h"

#include <Wire.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

namespace {

SemaphoreHandle_t gI2cMutex = nullptr;
bool gBegun = false;

}  // namespace

void i2cBusBegin(int sdaPin, int sclPin, uint32_t hz) {
  if (gI2cMutex == nullptr) {
    gI2cMutex = xSemaphoreCreateMutex();
  }
  Wire.begin(sdaPin, sclPin);
  Wire.setClock(hz);
  Wire.setTimeOut(50);
  gBegun = true;
}

void i2cBusRecover(int sdaPin, int sclPin, uint32_t hz) {
  if (gI2cMutex == nullptr) {
    gI2cMutex = xSemaphoreCreateMutex();
  }
  Wire.end();
  delay(5);
  // Release stuck slaves: brief clock pulses with SDA free.
  pinMode(sdaPin, INPUT_PULLUP);
  pinMode(sclPin, OUTPUT);
  for (int i = 0; i < 9; i++) {
    digitalWrite(sclPin, LOW);
    delayMicroseconds(5);
    digitalWrite(sclPin, HIGH);
    delayMicroseconds(5);
  }
  pinMode(sclPin, INPUT_PULLUP);
  delay(2);
  Wire.begin(sdaPin, sclPin);
  Wire.setClock(hz);
  Wire.setTimeOut(50);
  gBegun = true;
}

bool i2cBusLock(TickType_t ticks) {
  if (gI2cMutex == nullptr) {
    return true;
  }
  return xSemaphoreTake(gI2cMutex, ticks) == pdTRUE;
}

void i2cBusUnlock() {
  if (gI2cMutex != nullptr) {
    xSemaphoreGive(gI2cMutex);
  }
}

void i2cBusSetClock(uint32_t hz) {
  if (gBegun) {
    Wire.setClock(hz);
  }
}
