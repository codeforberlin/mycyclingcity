/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "shared_state.h"

#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

namespace {

SemaphoreHandle_t gMutex = nullptr;
SharedTelemetry gState;

}  // namespace

void sharedStateBegin() {
  if (gMutex == nullptr) {
    gMutex = xSemaphoreCreateMutex();
  }
}

void sharedStateWrite(const SharedTelemetry& in) {
  if (gMutex != nullptr) {
    xSemaphoreTake(gMutex, portMAX_DELAY);
  }
  gState = in;
  if (gMutex != nullptr) {
    xSemaphoreGive(gMutex);
  }
}

SharedTelemetry sharedStateRead() {
  SharedTelemetry out;
  if (gMutex != nullptr) {
    xSemaphoreTake(gMutex, portMAX_DELAY);
  }
  out = gState;
  if (gMutex != nullptr) {
    xSemaphoreGive(gMutex);
  }
  return out;
}
