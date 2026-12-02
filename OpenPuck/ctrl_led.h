// ctrl_led.h -- controller LED brightness: gesture control + re-apply on connect.
//
// Holding all four back buttons and moving the LEFT stick up/down steps the
// controller's LED brightness (Steam setting 45, SETTING_LED_USER_BRIGHTNESS,
// 1..100). The value is per emulated type (TypeCfg.ledBright, the same field the
// WebUSB panel edits) or, in the puck modes, cfgExt CFG_EXT_CTRL_LED, and is
// re-sent to each controller as it connects. In Steam mode, Steam rewrites the
// brightness at session start, so its own setting wins there.
#pragma once
#include <stdint.h>

// Pass the left-stick Y each fresh report while all four back buttons are held.
void ctrlLedFromStick(int16_t ly);

// Call on each controller (re)connect: re-applies the saved brightness.
void ctrlLedOnConnect(uint8_t slot);

// Call every loop(): forwards pending changes to the controllers.
void ctrlLedTask();
