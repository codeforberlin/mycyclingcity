/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * OLED status line and cycling metrics layout (128x64).
 */

#ifndef OLED_STATUS_H
#define OLED_STATUS_H

#include <Arduino.h>

/** Pulse / speed source. */
enum class PulseSource : uint8_t {
  Tacho = 0,
  Ftms = 1,
  FtmsHybrid = 2,
};

enum class OledDisplayMode : uint8_t {
  Live = 0,
  RoundFrozen = 1,
};

enum class OledFtmsControlMode : uint8_t {
  Power = 0,
  Grade = 1,
};

enum class OledFtmsLinkState : uint8_t {
  Off = 0,
  Scanning = 1,
  Connected = 2,
  Lost = 3,
};

extern PulseSource oledPulseSource;
extern OledDisplayMode oledServerDisplayMode;

struct OledStatusSnapshot {
  bool configMode = false;
  bool testActive = false;
  bool wifiUp = false;
  bool apiKeyError = false;
  bool mqttConnected = false;
  bool distanceUplinkMqtt = false;
  bool velosDownlinkMqtt = false;
  bool gameRealtimeEnabled = false;
  bool hasGameSession = false;
  PulseSource pulseSource = PulseSource::Tacho;
  OledDisplayMode displayMode = OledDisplayMode::Live;

  bool ftmsRuntimeEnabled = false;
  OledFtmsLinkState ftmsLink = OledFtmsLinkState::Off;
  OledFtmsControlMode ftmsMode = OledFtmsControlMode::Power;
  float ftmsTargetPowerW = 0.0f;
  float ftmsTargetGradePct = 0.0f;
  bool ftmsModeSupported = true;

  float speedKmh = 0.0f;
  float steeringDeg = 0.0f;
  bool steeringValid = false;
  char sessionKmDisplay[16] = "0,00";
  char velosDisplay[16] = "0";
  bool hasVelosFromServer = false;

  const char* riderName = nullptr;
  const char* idTagFallback = nullptr;
};

void fillOledStatusSnapshot(OledStatusSnapshot* out);

String formatStatusLine1(const OledStatusSnapshot& s);

#ifdef ENABLE_OLED
class U8G2;
void oledDrawCenteredLine(U8G2& display, const char* text, int y);
void oledDrawTruncatedCentered(U8G2& display, const char* text, int y, int maxWidthPx);
void drawCyclingScreen(U8G2& display, const OledStatusSnapshot& s);
void drawUserIntroScreen(
    U8G2& display,
    const OledStatusSnapshot& s,
    const char* primaryLine,
    const char* secondaryLine,
    bool twoLineIntro);
#endif

#endif