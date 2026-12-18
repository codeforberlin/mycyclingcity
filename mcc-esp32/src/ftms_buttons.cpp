/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "ftms_buttons.h"

#include "ftms_client.h"

#include <Arduino.h>

namespace {

constexpr uint32_t kDebounceMs = 30;
constexpr uint32_t kLongModeMs = 1200;
constexpr uint32_t kRebootMs = 20000;

bool gInited = false;
bool gBothWasDown = false;
uint32_t gBothDownSince = 0;
bool gModeToggledThisHold = false;
bool gRebootArmed = false;

bool gLPrev = false;
bool gRPrev = false;
uint32_t gLRiseMs = 0;
uint32_t gRRiseMs = 0;
bool gLConsumed = false;
bool gRConsumed = false;

bool readPressed(int pin) {
  // Active low with internal pull-up
  return digitalRead(pin) == LOW;
}

}  // namespace

void ftmsButtonsBegin() {
  pinMode(FTMS_BTN_L_PIN, INPUT_PULLUP);
  pinMode(FTMS_BTN_R_PIN, INPUT_PULLUP);
  gInited = true;
}

void ftmsButtonsLoop() {
  if (!gInited || !ftmsRuntimeEnabled()) {
    return;
  }

  const uint32_t now = millis();
  const bool lDown = readPressed(FTMS_BTN_L_PIN);
  const bool rDown = readPressed(FTMS_BTN_R_PIN);

  if (lDown && rDown) {
    if (!gBothWasDown) {
      gBothWasDown = true;
      gBothDownSince = now;
      gModeToggledThisHold = false;
      gRebootArmed = false;
      gLConsumed = true;
      gRConsumed = true;
    } else {
      const uint32_t held = now - gBothDownSince;
      if (!gModeToggledThisHold && held >= kLongModeMs) {
        ftmsToggleControlMode();
        gModeToggledThisHold = true;
      }
      if (!gRebootArmed && held >= kRebootMs) {
        gRebootArmed = true;
        Serial.println("[FTMS] both buttons >20s — restart");
        delay(100);
        ESP.restart();
      }
    }
    gLPrev = lDown;
    gRPrev = rDown;
    return;
  }

  if (gBothWasDown && !lDown && !rDown) {
    gBothWasDown = false;
  }

  // Short press L: rising then falling without long-both
  if (lDown && !gLPrev) {
    gLRiseMs = now;
    gLConsumed = false;
  }
  if (!lDown && gLPrev && !gLConsumed && !gBothWasDown) {
    if ((now - gLRiseMs) >= kDebounceMs && (now - gLRiseMs) < kLongModeMs) {
      if (ftmsCurrentModeSupported()) {
        ftmsNudgeTarget(+1);
      }
    }
  }

  if (rDown && !gRPrev) {
    gRRiseMs = now;
    gRConsumed = false;
  }
  if (!rDown && gRPrev && !gRConsumed && !gBothWasDown) {
    if ((now - gRRiseMs) >= kDebounceMs && (now - gRRiseMs) < kLongModeMs) {
      if (ftmsCurrentModeSupported()) {
        ftmsNudgeTarget(-1);
      }
    }
  }

  gLPrev = lDown;
  gRPrev = rDown;
}

bool ftmsButtonsShortPressEdge() {
  if (!gInited) {
    ftmsButtonsBegin();
  }

  static bool lPrev = false;
  static bool rPrev = false;
  static uint32_t lRiseMs = 0;
  static uint32_t rRiseMs = 0;

  const uint32_t now = millis();
  const bool lDown = readPressed(FTMS_BTN_L_PIN);
  const bool rDown = readPressed(FTMS_BTN_R_PIN);
  bool edge = false;

  // Ignore simultaneous hold (mode/reboot gesture).
  if (lDown && rDown) {
    lPrev = lDown;
    rPrev = rDown;
    return false;
  }

  if (lDown && !lPrev) {
    lRiseMs = now;
  }
  if (!lDown && lPrev) {
    const uint32_t held = now - lRiseMs;
    if (held >= kDebounceMs && held < kLongModeMs) {
      edge = true;
    }
  }

  if (rDown && !rPrev) {
    rRiseMs = now;
  }
  if (!rDown && rPrev) {
    const uint32_t held = now - rRiseMs;
    if (held >= kDebounceMs && held < kLongModeMs) {
      edge = true;
    }
  }

  lPrev = lDown;
  rPrev = rDown;
  return edge;
}
