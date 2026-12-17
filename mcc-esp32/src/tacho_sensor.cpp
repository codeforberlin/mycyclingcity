/* Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include "tacho_sensor.h"

bool TachoSensor::begin(int gpioPin, pcnt_unit_t pcntUnit) {
  pulsePin = gpioPin;
  unit = pcntUnit;
  pinMode(pulsePin, INPUT);

  pcnt_config_t cfg = {};
  cfg.pulse_gpio_num = pulsePin;
  cfg.ctrl_gpio_num = PCNT_PIN_NOT_USED;
  cfg.channel = PCNT_CHANNEL_0;
  cfg.unit = unit;
  cfg.pos_mode = PCNT_COUNT_INC;
  cfg.neg_mode = PCNT_COUNT_DIS;
  cfg.lctrl_mode = PCNT_MODE_KEEP;
  cfg.hctrl_mode = PCNT_MODE_KEEP;
  cfg.counter_h_lim = 32767;
  cfg.counter_l_lim = 0;
  if (pcnt_unit_config(&cfg) != ESP_OK) {
    return false;
  }
  // Hardware debounce (APB ticks); 1023 ≈ max filter on classic ESP32.
  pcnt_set_filter_value(unit, 1023);
  pcnt_filter_enable(unit);
  pcnt_counter_pause(unit);
  pcnt_counter_clear(unit);
  pcnt_counter_resume(unit);
  return true;
}

int16_t TachoSensor::readCount() const {
  int16_t count = 0;
  pcnt_get_counter_value(unit, &count);
  return count;
}

void TachoSensor::clear() {
  pcnt_counter_clear(unit);
}
