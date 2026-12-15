/*
 * Glance Clock, first Zephyr app: proves the board file on the family clock.
 * - The stock watchdog is fed by the board itself (boards/.../wdt_feed.c), in MCUboot and here.
 * - Three beeps at start, one per side-button press (stock's sound path, as firmware/hello v2+).
 * - Checks the external flash answers with its JEDEC ID and reads its first bytes (read only).
 * - Logs over RTT: reset reason, the 32 kHz clock source, uptime every 10 s.
 * The LED display is not driven yet: it shows whatever the drivers last latched.
 */
#include <zephyr/kernel.h>
#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/flash.h>
#include <zephyr/input/input.h>
#include <zephyr/sys/printk.h>
#include <nrfx.h>

/* --- sound ------------------------------------------------------------------------------------- */
#define PIN_SPEAKER 9
#define PIN_PWM1 13
#define TOP 64
#define AMPLITUDE 16
#define HOLD 62

static const struct gpio_dt_spec amp_en = GPIO_DT_SPEC_GET(DT_NODELABEL(amp_enable), gpios);
static const struct gpio_dt_spec snd_on = GPIO_DT_SPEC_GET(DT_NODELABEL(sound_on), gpios);
static uint16_t tone[2] __aligned(4) = { TOP / 2 + AMPLITUDE, TOP / 2 - AMPLITUDE };
static uint16_t pwm1_value[1] __aligned(4) = { 0x0178 };
static K_MUTEX_DEFINE(sound_lock);

static int sound_init(void)
{
	if (!gpio_is_ready_dt(&amp_en) || !gpio_is_ready_dt(&snd_on)) {
		return -ENODEV;
	}
	gpio_pin_configure_dt(&amp_en, GPIO_OUTPUT_INACTIVE);
	gpio_pin_configure_dt(&snd_on, GPIO_OUTPUT_ACTIVE);

	/* PWM1 on P0.13, inverted pin (idle high), as stock leaves it after a sound. */
	NRF_P0->OUTSET = 1u << PIN_PWM1;
	NRF_P0->PIN_CNF[PIN_PWM1] = 3;
	NRF_PWM1->PSEL.OUT[0] = PIN_PWM1;
	NRF_PWM1->ENABLE = 1;
	NRF_PWM1->MODE = 0;
	NRF_PWM1->PRESCALER = 0;
	NRF_PWM1->COUNTERTOP = 1023;
	NRF_PWM1->DECODER = 0;
	NRF_PWM1->SEQ[0].PTR = (uint32_t)pwm1_value;
	NRF_PWM1->SEQ[0].CNT = 1;
	NRF_PWM1->SEQ[0].REFRESH = 0;
	NRF_PWM1->SEQ[0].ENDDELAY = 0;
	NRF_PWM1->LOOP = 0;
	NRF_PWM1->SHORTS = 0;
	NRF_PWM1->TASKS_SEQSTART[0] = 1;

	NRF_P0->OUTCLR = 1u << PIN_SPEAKER;
	NRF_P0->PIN_CNF[PIN_SPEAKER] = 3;
	return 0;
}

/* About 2 kHz for `ms` milliseconds (each PWM loop is two tone periods, about 1 ms). */
static void beep(uint32_t ms)
{
	k_mutex_lock(&sound_lock, K_FOREVER);
	gpio_pin_set_dt(&amp_en, 1);
	k_msleep(5);
	NRF_PWM0->PSEL.OUT[0] = PIN_SPEAKER;
	NRF_PWM0->ENABLE = 1;
	NRF_PWM0->MODE = 0;
	NRF_PWM0->PRESCALER = 0;
	NRF_PWM0->COUNTERTOP = TOP;
	NRF_PWM0->DECODER = 0;
	for (int n = 0; n < 2; n++) {
		NRF_PWM0->SEQ[n].PTR = (uint32_t)tone;
		NRF_PWM0->SEQ[n].CNT = 2;
		NRF_PWM0->SEQ[n].REFRESH = HOLD - 1;
		NRF_PWM0->SEQ[n].ENDDELAY = 0;
	}
	NRF_PWM0->LOOP = ms;
	NRF_PWM0->SHORTS = PWM_SHORTS_LOOPSDONE_STOP_Msk;
	NRF_PWM0->EVENTS_LOOPSDONE = 0;
	NRF_PWM0->EVENTS_STOPPED = 0;
	NRF_PWM0->TASKS_SEQSTART[0] = 1;
	int64_t end = k_uptime_get() + ms + 100;
	while (!NRF_PWM0->EVENTS_STOPPED && k_uptime_get() < end) {
		k_msleep(1);
	}
	NRF_PWM0->TASKS_STOP = 1;
	NRF_PWM0->ENABLE = 0;
	NRF_PWM0->PSEL.OUT[0] = 0xFFFFFFFFu;
	NRF_P0->OUTCLR = 1u << PIN_SPEAKER;
	gpio_pin_set_dt(&amp_en, 0);
	k_mutex_unlock(&sound_lock);
}

/* --- side button (gpio-keys debounces it) -------------------------------------------------------- */
static atomic_t presses;
static void press_work_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	beep(60);
}
K_WORK_DEFINE(press_work, press_work_fn);

static void on_input(struct input_event *evt, void *user_data)
{
	ARG_UNUSED(user_data);
	if (evt->type == INPUT_EV_KEY && evt->code == INPUT_KEY_0 && evt->value) {
		atomic_inc(&presses);
		k_work_submit(&press_work);
	}
}
INPUT_CALLBACK_DEFINE(NULL, on_input, NULL);

/* --- external flash (read only) ------------------------------------------------------------------ */
static void ext_flash_check(void)
{
	const struct device *xf = DEVICE_DT_GET(DT_NODELABEL(ext_flash));

	if (!device_is_ready(xf)) {
		printk("external flash: NOT ready (JEDEC ID didn't match 1F 86 01, or no answer)\n");
		return;
	}
	uint8_t head[16];
	int err = flash_read(xf, 0, head, sizeof(head));

	if (err) {
		printk("external flash: read failed (%d)\n", err);
		return;
	}
	printk("external flash: ready (JEDEC 1F 86 01), first bytes:");
	for (size_t i = 0; i < sizeof(head); i++) {
		printk(" %02x", head[i]);
	}
	printk("\n");
}

int main(void)
{
	uint32_t resetreas = NRF_POWER->RESETREAS;

	NRF_POWER->RESETREAS = resetreas;
	printk("glance zephyr test: reset reason 0x%x, watchdog %s, 32 kHz clock LFCLKSTAT 0x%x\n",
	       resetreas, (NRF_WDT->RUNSTATUS & 1) ? "running (fed)" : "off",
	       NRF_CLOCK->LFCLKSTAT);

	if (sound_init() == 0) {
		for (int i = 0; i < 3; i++) {
			beep(150);
			k_msleep(150);
		}
	} else {
		printk("sound pins not ready\n");
	}
	ext_flash_check();

	for (;;) {
		k_msleep(10000);
		printk("up %lld s, %ld presses, LFCLKSTAT 0x%x\n", k_uptime_get() / 1000,
		       (long)atomic_get(&presses), NRF_CLOCK->LFCLKSTAT);
	}
	return 0;
}
