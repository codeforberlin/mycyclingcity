/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Shared Wire bus mutex (BMI270 + OLED).
 */

#ifndef I2C_BUS_H
#define I2C_BUS_H

#include <Arduino.h>
#include <freertos/FreeRTOS.h>

void i2cBusBegin(int sdaPin, int sclPin, uint32_t hz = 100000);
/** Wire.end + begin after a failed device probe (avoids SSD1306 stripe garbage). */
void i2cBusRecover(int sdaPin, int sclPin, uint32_t hz = 100000);
bool i2cBusLock(TickType_t ticks = pdMS_TO_TICKS(50));
void i2cBusUnlock();
void i2cBusSetClock(uint32_t hz);

#endif
