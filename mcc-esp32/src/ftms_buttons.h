/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Lid buttons for FTMS control when ftms_enabled.
 * Defaults: L=GPIO27, R=GPIO32 (classic ESP32 / D1 Mini). Override via build flags.
 */

#ifndef FTMS_BUTTONS_H
#define FTMS_BUTTONS_H

#include <stdint.h>

#ifndef FTMS_BTN_L_PIN
#define FTMS_BTN_L_PIN 27
#endif
#ifndef FTMS_BTN_R_PIN
#define FTMS_BTN_R_PIN 32
#endif

void ftmsButtonsBegin();
/** Poll buttons; call from loop when FTMS runtime mode is on. */
void ftmsButtonsLoop();

/**
 * Edge-detect short press on L or R (no target nudge).
 * For SoftAP config exit while FTMS owns the lid buttons.
 */
bool ftmsButtonsShortPressEdge();

#endif
