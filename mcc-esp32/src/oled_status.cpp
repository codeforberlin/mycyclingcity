/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "oled_status.h"

#include "configserver.h"
#include "imu_bmi270.h"
#include "mqtt_transport.h"
#include "velos.h"

#ifdef ENABLE_OLED
#include <U8g2lib.h>
#endif

#include <WiFi.h>
#include <cstring>
#include <math.h>

extern bool configMode;
extern bool testActive;
extern bool apiKeyErrorActive;
extern float currentSpeed_kmh;
extern float totalDistance_mm;
extern float wheel_size;
extern float paedagogischer_bonus;
extern char displayedSessionVelosStr[];
extern bool hasSessionVelosFromServer;
extern bool oledSteeringChevronsEnabled;

PulseSource oledPulseSource = PulseSource::Tacho;
OledDisplayMode oledServerDisplayMode = OledDisplayMode::Live;

void fillOledStatusSnapshot(OledStatusSnapshot* out) {
  if (out == nullptr) {
    return;
  }
  OledStatusSnapshot s;
  s.configMode = configMode;
  s.testActive = testActive;
  s.wifiUp = (WiFi.status() == WL_CONNECTED);
  s.apiKeyError = apiKeyErrorActive;
  s.distanceUplinkMqtt = distanceUplinkUsesMqtt();
  s.velosDownlinkMqtt = velosDownlinkUsesMqtt();
  s.mqttConnected = mqttTransportWanted() && mqttIsConnected();
  s.gameRealtimeEnabled = gameRealtimeEnabled;
  s.hasGameSession = gameSessionId.length() > 0;
  s.pulseSource = oledPulseSource;
  s.displayMode = oledServerDisplayMode;
  s.speedKmh = currentSpeed_kmh;
  s.steeringValid = imuOk();
  s.steeringDeg = imuSteeringDeg();
  s.hasVelosFromServer = hasSessionVelosFromServer;
  formatLocalKmDE(totalDistance_mm / 1000000.0f, s.sessionKmDisplay, sizeof(s.sessionKmDisplay));

  if (s.displayMode == OledDisplayMode::RoundFrozen && hasSessionVelosFromServer) {
    strncpy(s.velosDisplay, displayedSessionVelosStr, sizeof(s.velosDisplay) - 1);
    s.velosDisplay[sizeof(s.velosDisplay) - 1] = '\0';
  } else {
    const int localVelos = calcVelos(
        totalDistance_mm / 1000000.0f, wheel_size, paedagogischer_bonus);
    const int shownVelos = liveVelosForDisplay(
        localVelos, displayedSessionVelosStr, hasSessionVelosFromServer);
    formatVelosDE(shownVelos, s.velosDisplay, sizeof(s.velosDisplay));
  }

  *out = s;
}

String formatStatusLine1(const OledStatusSnapshot& s) {
  if (!s.wifiUp && !s.configMode) {
    return "WLAN: offline";
  }
  if (s.configMode) {
    return "CONFIG";
  }

  String base;
  const bool ftms = s.pulseSource == PulseSource::Ftms || s.pulseSource == PulseSource::FtmsHybrid;
  if (s.testActive) {
    base = "TEST ";
  } else if (ftms) {
    base = "FTMS ";
  } else {
    base = "TACHO ";
  }
  // Line 1 protocol matches IoT Distanz-Uplink (MQTT or HTTP), not config/heartbeat.
  base += s.distanceUplinkMqtt ? "MQTT" : "HTTP";

  if (s.gameRealtimeEnabled && s.hasGameSession) {
    base += " GAME";
  }
  if (s.displayMode == OledDisplayMode::RoundFrozen) {
    base += " *";
  }
  return base;
}

#ifdef ENABLE_OLED
void oledDrawCenteredLine(U8G2& display, const char* text, int y) {
  int w = display.getStrWidth(text);
  display.setCursor((128 - w) / 2, y);
  display.print(text);
}

void oledDrawTruncatedCentered(U8G2& display, const char* text, int y, int maxWidthPx) {
  String line = text ? String(text) : String("");
  while (line.length() > 0 && display.getStrWidth(line.c_str()) > maxWidthPx) {
    line = line.substring(0, line.length() - 1);
  }
  if (line.length() < strlen(text ? text : "")) {
    if (line.length() >= 1) {
      line = line.substring(0, line.length() - 1);
      line += ".";
    }
  }
  oledDrawCenteredLine(display, line.c_str(), y);
}

static void oledDrawTruncatedAt(U8G2& display, const char* text, int x, int y, int maxWidthPx) {
  String line = text ? String(text) : String("");
  const size_t fullLen = line.length();
  while (line.length() > 0 && display.getStrWidth(line.c_str()) > maxWidthPx) {
    line = line.substring(0, line.length() - 1);
  }
  if (line.length() < fullLen && line.length() >= 1) {
    line = line.substring(0, line.length() - 1);
    line += ".";
  }
  display.drawStr(x, y, line.c_str());
}

static void oledDrawTruncatedLeft(U8G2& display, const char* text, int y, int maxWidthPx) {
  oledDrawTruncatedAt(display, text, 0, y, maxWidthPx);
}

// Speed left + km on the right; kmMinStartX leaves room for e.g. km: 123,45 (3 digits before comma).
static void oledDrawRegionRightAligned(
    U8G2& display, const char* text, int y, int regionStartX, int regionEndPx) {
  if (text == nullptr || text[0] == '\0') {
    return;
  }
  const int maxWidthPx = regionEndPx - regionStartX;
  String line = String(text);
  const size_t fullLen = line.length();
  while (line.length() > 0 && display.getStrWidth(line.c_str()) > maxWidthPx) {
    line = line.substring(0, line.length() - 1);
  }
  if (line.length() < fullLen && line.length() >= 1) {
    line = line.substring(0, line.length() - 1);
    line += ".";
  }
  int w = display.getStrWidth(line.c_str());
  int x = regionEndPx - w;
  if (x < regionStartX) {
    x = regionStartX;
  }
  display.drawStr(x, y, line.c_str());
}

static constexpr int kOledSpeedMaxWidthPx = 54;
static constexpr int kOledKmRegionStartX = 56;
static constexpr int kOledRightEdgePx = 128;

static void oledSteeringChevrons(float steeringDeg, char* leftOut, size_t leftLen, char* rightOut, size_t rightLen) {
  if (leftOut == nullptr || rightOut == nullptr || leftLen == 0 || rightLen == 0) {
    return;
  }
  leftOut[0] = '\0';
  rightOut[0] = '\0';
  const float mag = fabsf(steeringDeg);
  int level = 0;
  if (mag >= 15.0f) {
    level = 3;
  } else if (mag >= 6.0f) {
    level = 2;
  } else if (mag >= 1.5f) {
    level = 1;
  }
  if (level <= 0) {
    return;
  }
  // Display L/R is mirrored vs sensor yaw (mount / rider view).
  if (steeringDeg < 0.0f) {
    static const char* kRight[] = {"", ">", ">>", ">>>"};
    strncpy(rightOut, kRight[level], rightLen - 1);
    rightOut[rightLen - 1] = '\0';
  } else {
    static const char* kLeft[] = {"", "<", "<<", "<<<"};
    strncpy(leftOut, kLeft[level], leftLen - 1);
    leftOut[leftLen - 1] = '\0';
  }
}

void drawCyclingScreen(U8G2& display, const OledStatusSnapshot& s) {
  display.clearBuffer();
  display.setFont(u8g2_font_7x14_tf);

  String status = formatStatusLine1(s);
  char leftChev[5] = "";
  char rightChev[5] = "";
  if (s.steeringValid && oledSteeringChevronsEnabled) {
    oledSteeringChevrons(s.steeringDeg, leftChev, sizeof(leftChev), rightChev, sizeof(rightChev));
  }
  if (leftChev[0] != '\0' || rightChev[0] != '\0') {
    display.drawStr(0, 12, leftChev);
    const int rightW = display.getStrWidth(rightChev);
    display.drawStr(128 - rightW, 12, rightChev);
    constexpr int kSideMargin = 24;
    String mid = status;
    const int midMax = 128 - 2 * kSideMargin;
    while (mid.length() > 0 && display.getStrWidth(mid.c_str()) > midMax) {
      mid = mid.substring(0, mid.length() - 1);
    }
    const int midW = display.getStrWidth(mid.c_str());
    display.drawStr(kSideMargin + (midMax - midW) / 2, 12, mid.c_str());
  } else {
    oledDrawTruncatedCentered(display, status.c_str(), 12, 126);
  }

  if (s.riderName != nullptr && strlen(s.riderName) > 0 && strcmp(s.riderName, "NULL") != 0) {
    oledDrawTruncatedCentered(display, s.riderName, 28, 126);
  } else if (s.idTagFallback != nullptr && s.idTagFallback[0] != '\0') {
    String tagLine = String("Tag: ") + s.idTagFallback;
    oledDrawTruncatedCentered(display, tagLine.c_str(), 28, 126);
  } else {
    oledDrawCenteredLine(display, "---", 28);
  }

  char speedPart[24];
  snprintf(speedPart, sizeof(speedPart), "%.1f", s.speedKmh);
  for (char* p = speedPart; *p; p++) {
    if (*p == '.') {
      *p = ',';
      break;
    }
  }

  char speedLine[20];
  snprintf(speedLine, sizeof(speedLine), "v: %s", speedPart);
  oledDrawTruncatedLeft(display, speedLine, 44, kOledSpeedMaxWidthPx);

  char kmLine[24];
  snprintf(kmLine, sizeof(kmLine), "km: %s", s.sessionKmDisplay);
  oledDrawRegionRightAligned(display, kmLine, 44, kOledKmRegionStartX, kOledRightEdgePx);

  char velosLine[28];
  if (s.displayMode == OledDisplayMode::RoundFrozen) {
    snprintf(velosLine, sizeof(velosLine), "Velos: %s *", s.velosDisplay);
  } else {
    snprintf(velosLine, sizeof(velosLine), "Velos: %s", s.velosDisplay);
  }
  oledDrawTruncatedLeft(display, velosLine, 60, 126);

  display.sendBuffer();
}

void drawUserIntroScreen(
    U8G2& display,
    const OledStatusSnapshot& s,
    const char* primaryLine,
    const char* secondaryLine,
    bool twoLineIntro) {
  display.clearBuffer();
  display.setFont(u8g2_font_7x14_tf);

  String status = formatStatusLine1(s);
  oledDrawTruncatedCentered(display, status.c_str(), 12, 126);

  if (twoLineIntro && primaryLine != nullptr && primaryLine[0] != '\0') {
    oledDrawCenteredLine(display, primaryLine, 28);
    if (secondaryLine != nullptr) {
      oledDrawTruncatedCentered(display, secondaryLine, 50, 126);
    }
  } else if (primaryLine != nullptr && strcmp(primaryLine, "Benutzer:") == 0) {
    oledDrawCenteredLine(display, "Benutzer:", 28);
    if (secondaryLine != nullptr) {
      oledDrawTruncatedCentered(display, secondaryLine, 50, 126);
    }
  } else if (secondaryLine != nullptr) {
    oledDrawTruncatedCentered(display, secondaryLine, 36, 126);
  }

  display.sendBuffer();
}
#endif