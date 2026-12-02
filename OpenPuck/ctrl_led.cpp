#include "ctrl_led.h"
#include <Arduino.h>
#include "config.h"
#include "haptics.h"
#include "steam_commands.h"

// SDL's home-LED hint uses the same 0..100 range for this setting. 0 is kept
// as "no override" (TypeCfg's existing meaning), so the gesture floors at 1.
#define CTRL_LED_MIN 1
#define CTRL_LED_MAX 100

static bool s_pending = false;
static unsigned long s_lastSendMs = 0;

static uint8_t ctrlLedGet()
{
	if (g_etype < ET_COUNT)
		return g_type[g_etype].ledBright;
	uint8_t v = cfgExtRead(CFG_EXT_CTRL_LED);
	return v <= CTRL_LED_MAX ? v : 0;
}

static void ctrlLedPut(uint8_t v)
{
	if (g_etype < ET_COUNT) {
		g_type[g_etype].ledBright = v;
		g_ledBright = v;
	} else {
		cfgExtWrite(CFG_EXT_CTRL_LED, v);
	}
}

static void ctrlLedSend(uint8_t slot, uint8_t v)
{
	uint8_t pl[3] = { SETTING_LED_USER_BRIGHTNESS, v, 0x00 };
	relayEnqueue(IBEX_CMD_SET_SETTINGS_VALUES, pl, sizeof pl, false, slot);
}

void ctrlLedFromStick(int16_t ly)
{
	// Same ~26% dead-zone as the dongle gesture on the right stick.
	const int16_t DEAD = 8000;
	if (ly > -DEAD && ly < DEAD)
		return;

	// 1% per 25 ms: a full sweep in ~2.5 s.
	static unsigned long lastMs = 0;
	unsigned long now = millis();
	if (now - lastMs < 25u)
		return;
	lastMs = now;

	// Unset means the controller is at its default, which is full brightness.
	int v = ctrlLedGet();
	if (v == 0)
		v = CTRL_LED_MAX;

	// Stick up (ly > 0) brightens, matching the dongle gesture.
	v += ly > 0 ? 1 : -1;
	if (v < CTRL_LED_MIN)
		v = CTRL_LED_MIN;
	else if (v > CTRL_LED_MAX)
		v = CTRL_LED_MAX;
	if (v == ctrlLedGet())
		return;

	// RAM copy now, so a mode-switch reboot (saveMode -> saveCfg) keeps it;
	// the deferred save covers a plain unplug.
	ctrlLedPut((uint8_t)v);
	s_pending = true;
	saveCfgSoon();
}

void ctrlLedTask()
{
	// Each send is an RF relay sharing the queue with haptics, so forward only
	// the latest value, at most ~8 times a second, while the stick is held.
	if (!s_pending || millis() - s_lastSendMs < 120u)
		return;
	s_pending = false;
	s_lastSendMs = millis();

	// 0xFF = every connected controller; the saved value is global, not per pad
	ctrlLedSend(0xFF, ctrlLedGet());
}

void ctrlLedOnConnect(uint8_t slot)
{
	uint8_t v = ctrlLedGet();
	if (v)
		ctrlLedSend(slot, v);
}
