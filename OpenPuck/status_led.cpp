#include "status_led.h"
#include <Arduino.h>

#if defined(OPK_BOARD_MDK_DONGLE)
#include <Adafruit_TinyUSB.h>
#include <nrf_gpio.h>
#include "config.h"
#include "rf_link.h"

// makerdiary nRF52840 MDK USB Dongle (also sold by GeeekPi): one RGB LED,
// each die active-low on port 0.
#define MDK_LED_R NRF_GPIO_PIN_MAP(0, 23)
#define MDK_LED_G NRF_GPIO_PIN_MAP(0, 22)
#define MDK_LED_B NRF_GPIO_PIN_MAP(0, 24)

#ifndef MDK_LED_BRIGHT
// 0..255 ceiling; the bare die at full current is glaring through the case
#define MDK_LED_BRIGHT 96
#endif

// Live ceiling, adjusted by the all-back + right-stick gesture and persisted in
// cfgExt so it survives mode switches (which reboot) and power cycles. Floored
// above zero so the gesture can never leave the dongle looking dead.
#define MDK_LED_BRIGHT_MIN 6
#define MDK_LED_BRIGHT_MAX 254
static uint8_t g_mdkBright = MDK_LED_BRIGHT;
static bool g_mdkBrightLoaded = false;

// cfg.bin is read in setup() after ledInit(), so the saved value is picked up
// on first use instead.
static void mdkLoadBright()
{
	if (g_mdkBrightLoaded)
		return;
	g_mdkBrightLoaded = true;
	uint8_t v = cfgExtRead(CFG_EXT_DONGLE_LED);
	if (v >= MDK_LED_BRIGHT_MIN && v <= MDK_LED_BRIGHT_MAX)
		g_mdkBright = v;
}

#define PULSE_MS 500u
#define BREATHE_MS 3000u
#define FRAME_MS 20u

// 16 MHz / 1000 = 16 kHz: no visible flicker, and enough steps that the
// gamma-squared dim end of the breathe stays smooth.
#define PWM_TOP 1000u

struct Rgb {
	uint8_t r, g, b;
};

// Indexed by MODE_*. Grouped by console family so the colour says "what am I
// plugged in as" at a glance: Valve blue, Xbox green, Nintendo red,
// PlayStation deep blue, generic HID purple/orange/magenta.
static const Rgb MODE_COLOR[MODE_MAX + 1] = {
	/* MODE_STEAM     */ { 0x10, 0x60, 0xff },
	/* MODE_XBOX      */ { 0x00, 0xff, 0x00 },
	/* MODE_SW_HORI   */ { 0xff, 0x00, 0x00 },
	/* MODE_LIZARD    */ { 0xff, 0xff, 0xff },
	/* MODE_SW_PRO    */ { 0xff, 0x00, 0x00 },
	/* MODE_PS5       */ { 0x00, 0x00, 0xff },
	/* MODE_HIDGYRO   */ { 0xff, 0x00, 0xff },
	/* MODE_PS5_GAME  */ { 0x00, 0x00, 0xff },
	/* MODE_DS4_GAME  */ { 0x00, 0x00, 0xff },
	/* MODE_PS3       */ { 0x00, 0x00, 0xff },
	/* MODE_XBOX_OG   */ { 0x00, 0xff, 0x00 },
	/* MODE_DINPUT    */ { 0xff, 0x50, 0x00 },
	/* MODE_SINPUT    */ { 0x80, 0x00, 0xff },
	/* MODE_PS5_AUTH  */ { 0x00, 0x00, 0xff },
};

// The PWM peripheral reads the sequence by EasyDMA, so it must live in RAM.
static uint16_t g_seq[4];
static bool g_ready = false;
static unsigned long g_pulseMs = 0;
static bool g_lit = false;
static unsigned long g_frameMs = 0;

static uint16_t duty(uint8_t c, uint16_t level)
{
	// level is 0..255; bit 15 clear = output starts low, which lights an
	// active-low LED for the first `duty` counts of each period.
	return (uint16_t)((uint32_t)c * level * PWM_TOP / (255u * 255u));
}

static void ledShow(Rgb c, uint16_t level)
{
	g_seq[0] = duty(c.r, level);
	g_seq[1] = duty(c.g, level);
	g_seq[2] = duty(c.b, level);
	g_seq[3] = 0;

	// With LOOP=0 the PWM keeps driving the last value after the one-shot
	// sequence ends, so a restart is all an update needs.
	NRF_PWM3->TASKS_SEQSTART[0] = 1;
}

static void mdkBegin()
{
	// Mode 13 reuses P0.22/P0.24 as MAX3421E SPI; leave them alone there.
	if (g_ready || g_usbMode > MODE_MAX || g_usbMode == MODE_PS5_AUTH)
		return;

	const uint32_t pins[3] = { MDK_LED_R, MDK_LED_G, MDK_LED_B };
	for (int i = 0; i < 3; i++) {
		nrf_gpio_pin_set(pins[i]);
		nrf_gpio_cfg_output(pins[i]);
		NRF_PWM3->PSEL.OUT[i] = pins[i];
	}
	NRF_PWM3->PSEL.OUT[3] = 0xFFFFFFFFu;
	NRF_PWM3->MODE = PWM_MODE_UPDOWN_Up;
	NRF_PWM3->PRESCALER = PWM_PRESCALER_PRESCALER_DIV_1;
	NRF_PWM3->COUNTERTOP = PWM_TOP;
	NRF_PWM3->LOOP = 0;
	uint32_t load = PWM_DECODER_LOAD_Individual << PWM_DECODER_LOAD_Pos;
	uint32_t step = PWM_DECODER_MODE_RefreshCount << PWM_DECODER_MODE_Pos;
	NRF_PWM3->DECODER = load | step;
	NRF_PWM3->SEQ[0].PTR = (uint32_t)g_seq;
	NRF_PWM3->SEQ[0].CNT = 4;
	NRF_PWM3->SEQ[0].REFRESH = 0;
	NRF_PWM3->SEQ[0].ENDDELAY = 0;
	NRF_PWM3->ENABLE = 1;
	g_ready = true;
	mdkLoadBright();
	ledShow({ 0, 0, 0 }, 0);
}

// ledInit runs before loadCfg, so the mode isn't known yet; the PWM is brought
// up lazily from the first ledTask / ledWakePulse instead.
void ledInit()
{
}

void ledWakePulse()
{
	mdkBegin();
	if (!g_ready)
		return;
	g_pulseMs = millis();
	g_lit = true;
	ledShow({ 0xff, 0xff, 0xff }, 255);
}

void ledTask()
{
	mdkBegin();
	if (!g_ready)
		return;
	unsigned long now = millis();
	if (g_lit) {
		if (now - g_pulseMs < PULSE_MS)
			return;
		g_lit = false;
	}
	if (now - g_frameMs < FRAME_MS)
		return;
	g_frameMs = now;

	// Host asleep: stay dark like the stock indicator, so the wake flash is
	// the only thing that lights while suspended.
	if (USBDevice.suspended()) {
		ledShow({ 0, 0, 0 }, 0);
		return;
	}

	uint16_t level = g_mdkBright;
	if (!anySlotLinkUp()) {
		// Breathe 10%..100% while no controller is linked; squared so the
		// ramp looks linear to the eye.
		uint32_t t = now % BREATHE_MS;
		uint32_t tri = t < BREATHE_MS / 2 ? t : BREATHE_MS - t;
		uint32_t f = 26 + tri * (255 - 26) / (BREATHE_MS / 2);
		level = (uint16_t)(g_mdkBright * f * f / (255u * 255u));
	}
	ledShow(MODE_COLOR[g_usbMode], level);
}

void ledBrightnessFromStick(int16_t ry)
{
	// ~26% stick deflection: clear of drift/centering slop, easy to hold past.
	const int16_t DEAD = 8000;
	if (ry > -DEAD && ry < DEAD)
		return;

	// Reports arrive at the 250 Hz poll rate; stepping every one would slam
	// min..max in a blink. Gate to ~40 Hz and step 2/255 so a full hold is a
	// smooth ~3 s sweep across the range.
	static unsigned long lastMs = 0;
	unsigned long now = millis();
	if (now - lastMs < 25u)
		return;
	lastMs = now;

	// Stick up (ry > 0) brightens. Flip the comparison if your stick's Y is
	// inverted relative to this.
	mdkLoadBright();
	int v = g_mdkBright + (ry > 0 ? 2 : -2);
	if (v < MDK_LED_BRIGHT_MIN)
		v = MDK_LED_BRIGHT_MIN;
	else if (v > MDK_LED_BRIGHT_MAX)
		v = MDK_LED_BRIGHT_MAX;
	if (v == g_mdkBright)
		return;
	g_mdkBright = (uint8_t)v;

	// RAM copy now, so a mode-switch reboot (saveMode -> saveCfg) keeps it;
	// the deferred save covers a plain unplug.
	cfgExtWrite(CFG_EXT_DONGLE_LED, g_mdkBright);
	saveCfgSoon();
}

#else

#if defined(OPK_BOARD_MDBT50Q_CX_40)
#include <nrf_gpio.h>

// The borrowed RX variant does not map the CX-40's active-low P0.08 LED.
#define WAKE_LED_PIN NRF_GPIO_PIN_MAP(0, 8)
#undef WAKE_LED_ON
#define WAKE_LED_ON LOW
#endif

#define WAKE_LED_OFF ((WAKE_LED_ON) == HIGH ? LOW : HIGH)
#define PULSE_MS 500u // wake flash duration

static unsigned long g_pulseMs = 0;
static bool g_lit = false;

static void ledWrite(int level)
{
#if defined(OPK_BOARD_MDBT50Q_CX_40)
	nrf_gpio_pin_write(WAKE_LED_PIN, level);
#else
	digitalWrite(WAKE_LED_PIN_A, level);
	digitalWrite(WAKE_LED_PIN_B, level);
#endif
}

void ledInit()
{
#if defined(OPK_BOARD_MDBT50Q_CX_40)
	nrf_gpio_cfg_output(WAKE_LED_PIN);
#else
	pinMode(WAKE_LED_PIN_A, OUTPUT);
	pinMode(WAKE_LED_PIN_B, OUTPUT);
#endif
	ledWrite(WAKE_LED_OFF);
}

void ledWakePulse()
{
	g_pulseMs = millis();
	g_lit = true;

	// light immediately at the remoteWakeup() call site, not on the next loop
	ledWrite(WAKE_LED_ON);
}

void ledTask()
{
	if (g_lit && millis() - g_pulseMs >= PULSE_MS) {
		g_lit = false;
		ledWrite(WAKE_LED_OFF);
	}
}

// No adjustable RGB LED on these boards; the gesture does nothing.
void ledBrightnessFromStick(int16_t ry)
{
	(void)ry;
}

#endif
