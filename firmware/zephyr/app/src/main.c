/*
 * Glance Clock, first Zephyr app: proves the board file on the family clock.
 * - The stock watchdog is fed by the board itself (boards/.../wdt_feed.c), in MCUboot and here.
 * - Three beeps at start, one per side-button press (stock's sound path, as firmware/hello v2+).
 * - Checks the external flash answers with its JEDEC ID and reads its first bytes (read only).
 * - Logs over RTT: reset reason, the 32 kHz clock source, uptime every 10 s.
 * - Bluetooth: advertises as "Glance Z" and takes firmware updates over SMP (mcumgr); MCUboot
 *   checks our signature. A new image runs once as a test and stays only if it confirms itself,
 *   which this app does once Bluetooth is up (otherwise MCUboot swaps the old one back).
 * The LED display is not driven yet: it shows whatever the drivers last latched.
 */
#include <zephyr/kernel.h>
#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/flash.h>
#include <zephyr/input/input.h>
#include <zephyr/sys/printk.h>
#include <zephyr/bluetooth/bluetooth.h>
#include <zephyr/bluetooth/conn.h>
#include <zephyr/dfu/mcuboot.h>
#include <zephyr/app_version.h>
#include <zephyr/init.h>
#include <nrfx.h>
#include "display.h"

/* --- boot record: survives a reset (not a power loss), so the next boot can tell how far the last
 * one got. RESETREAS is read at the earliest init, before anything else can clear it. */
#define REC_MAGIC 0x474C4E43u
struct boot_rec {
	uint32_t magic;
	uint32_t boots;
	uint32_t resetreas;      /* this boot's */
	uint32_t stage;          /* how far this boot got */
	int32_t confirm_rc;
	uint32_t version;
};
static __noinit struct boot_rec rec;
static struct boot_rec last;     /* the previous boot's record, copied at start */

static int boot_rec_early(void)
{
	uint32_t rr = NRF_POWER->RESETREAS;

	NRF_POWER->RESETREAS = rr;
	if (rec.magic == REC_MAGIC) {
		last = rec;
	} else {
		rec.boots = 0;
	}
	rec.magic = REC_MAGIC;
	rec.boots++;
	rec.resetreas = rr;
	rec.stage = 1;
	rec.confirm_rc = 0x7FFF;
	rec.version = (APP_VERSION_MAJOR << 16) | (APP_VERSION_MINOR << 8) | APP_PATCHLEVEL;
	return 0;
}
SYS_INIT(boot_rec_early, EARLY, 1);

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

/* --- Bluetooth --------------------------------------------------------------------------------- */
/* The SMP service UUID, advertised so update tools find the clock. */
static const struct bt_data ad[] = {
	BT_DATA_BYTES(BT_DATA_FLAGS, (BT_LE_AD_GENERAL | BT_LE_AD_NO_BREDR)),
	BT_DATA_BYTES(BT_DATA_UUID128_ALL,
		      0x84, 0xaa, 0x60, 0x74, 0x52, 0x8a, 0x8b, 0x86,
		      0xd3, 0x4c, 0xb7, 0x1d, 0x1d, 0xdc, 0x53, 0x8d),
};
static const struct bt_data sd[] = {
	BT_DATA(BT_DATA_NAME_COMPLETE, CONFIG_BT_DEVICE_NAME, sizeof(CONFIG_BT_DEVICE_NAME) - 1),
};

static int adv_start_now(void)
{
	int err = bt_le_adv_start(BT_LE_ADV_CONN_FAST_2, ad, ARRAY_SIZE(ad), sd, ARRAY_SIZE(sd));

	if (err && err != -EALREADY) {
		printk("advertising failed (%d)\n", err);
		return err;
	}
	return 0;
}

static void adv_restart(struct k_work *w)
{
	ARG_UNUSED(w);
	adv_start_now();
}
K_WORK_DEFINE(adv_work, adv_restart);

static void on_connected(struct bt_conn *conn, uint8_t err)
{
	ARG_UNUSED(conn);
	printk("bluetooth: %s (%u)\n", err ? "connect failed" : "connected", err);
}

static void on_disconnected(struct bt_conn *conn, uint8_t reason)
{
	ARG_UNUSED(conn);
	printk("bluetooth: disconnected (0x%02x)\n", reason);
}

/* The connection object is free again: advertise for the next one. */
static void on_recycled(void)
{
	k_work_submit(&adv_work);
}

BT_CONN_CB_DEFINE(conn_cb) = {
	.connected = on_connected,
	.disconnected = on_disconnected,
	.recycled = on_recycled,
};

/* Our own identity address: the chip's FICR address (F6:E0:EA:4A:DC:85 on the family clock) with one
 * bit flipped in its middle byte. The laptop keeps a bond with stock's keys for the chip address, and
 * BlueZ would try those stale keys on every connect. Still a random static address (top bits 11). */
static int bluetooth_identity(void)
{
	bt_addr_le_t addr = { .type = BT_ADDR_LE_RANDOM };
	uint32_t lo = NRF_FICR->DEVICEADDR[0], hi = NRF_FICR->DEVICEADDR[1];

	addr.a.val[0] = lo;
	addr.a.val[1] = lo >> 8;
	addr.a.val[2] = lo >> 16;
	addr.a.val[3] = (lo >> 24) ^ 0x01;
	addr.a.val[4] = hi;
	addr.a.val[5] = (hi >> 8) | 0xC0;
	int id = bt_id_create(&addr, NULL);
	char str[BT_ADDR_LE_STR_LEN];

	bt_addr_le_to_str(&addr, str, sizeof(str));
	printk("bluetooth: identity %s (%d)\n", str, id);
	return id < 0 ? id : 0;
}

static int bluetooth_start(void)
{
	int err = bluetooth_identity();

	if (err) {
		return err;
	}
	err = bt_enable(NULL);

	if (err) {
		printk("bluetooth: enable failed (%d)\n", err);
		return err;
	}
	return adv_start_now();
}

/* Test pattern: HELLO on the matrix; outer ring a colour wheel from red at 12 o'clock; ring 1
 * red, green, blue and white at 12, 3, 6 and 9; ring 2 a white ramp, dim at 12 and brightening
 * clockwise; inner ring yellow at the 12 hour points. A wrong map shows as breaks or jumps. */
static void display_test_pattern(void)
{
	static const uint8_t hello[32] = {
		0x00, 0x7f, 0x08, 0x08, 0x08, 0x7f, 0x00, 0x7f, 0x49, 0x49, 0x49, 0x41, 0x00, 0x7f, 0x40, 0x40,
		0x40, 0x40, 0x00, 0x7f, 0x40, 0x40, 0x40, 0x40, 0x00, 0x3e, 0x41, 0x41, 0x41, 0x3e, 0x00, 0x00,
	};

	display_clear();
	display_set_columns(hello);
	for (unsigned int p = 0; p < 48; p++) {
		unsigned int seg = p / 8, f = (p % 8) * 255 / 8;
		uint8_t r = 0, g = 0, b = 0;

		switch (seg) {      /* hue wheel: red, yellow, green, cyan, blue, magenta */
		case 0: r = 255; g = f; break;
		case 1: r = 255 - f; g = 255; break;
		case 2: g = 255; b = f; break;
		case 3: g = 255 - f; b = 255; break;
		case 4: b = 255; r = f; break;
		default: r = 255; b = 255 - f; break;
		}
		display_set_ring(0, p, r, g, b);
		display_set_ring(2, p, 5 * p + 10, 5 * p + 10, 5 * p + 10);
		if (p % 4 == 0) {
			display_set_ring(3, p, 255, 160, 0);
		}
	}
	display_set_ring(1, 0, 255, 0, 0);
	display_set_ring(1, 12, 0, 255, 0);
	display_set_ring(1, 24, 0, 0, 255);
	display_set_ring(1, 36, 255, 255, 255);
}

static void display_off(struct k_work *w)
{
	ARG_UNUSED(w);
	display_scan_stop();
	printk("display: test pattern off\n");
}
static K_WORK_DELAYABLE_DEFINE(display_off_work, display_off);

int main(void)
{
	rec.stage = 2;
	printk("glance zephyr test %s: boot %u, reset reason 0x%x, watchdog %s, LFCLKSTAT 0x%x\n",
	       APP_VERSION_STRING, rec.boots, rec.resetreas,
	       (NRF_WDT->RUNSTATUS & 1) ? "running (fed)" : "off", NRF_CLOCK->LFCLKSTAT);
	if (last.magic == REC_MAGIC) {
		printk("last boot: version 0x%06x reached stage %u, confirm rc %d\n",
		       last.version, last.stage, last.confirm_rc);
	}
	printk("record at %p\n", &rec);

	if (sound_init() == 0) {
		for (int i = 0; i < 3; i++) {
			beep(150);
			k_msleep(150);
		}
	} else {
		printk("sound pins not ready\n");
	}
	rec.stage = 3;
	ext_flash_check();
	rec.stage = 4;

	/* Keep this image only once it advertises, so an update can always be retried. */
	if (bluetooth_start() == 0) {
		bool was = boot_is_img_confirmed();

		rec.stage = 5;
		printk("bluetooth up; image %s\n", was ? "confirmed" : "on test, confirming");
		if (!was) {
			rec.confirm_rc = boot_write_img_confirmed();
		}
		rec.stage = 6;
		if (!was && rec.confirm_rc == 0) {
			printk("image confirmed: MCUboot keeps it\n");
		} else {
			printk("image %s\n", was ? "already confirmed" : "NOT confirmed");
		}
	}

	/* LED bus: blanked, then driven by hand over SWD through the probe mailbox (display.c). */
	int derr = display_init();

	printk("display: blanked (%d), probe mailbox at %p\n", derr, display_probe_mailbox());
	display_test_pattern();
	printk("display: test pattern for 60 s (%d)\n", display_scan_start());
	k_work_reschedule(&display_off_work, K_SECONDS(60));
	display_probe_start();

	rec.stage = 7;
	for (;;) {
		k_msleep(10000);
		printk("up %lld s, %ld presses, LFCLKSTAT 0x%x\n", k_uptime_get() / 1000,
		       (long)atomic_get(&presses), NRF_CLOCK->LFCLKSTAT);
	}
	return 0;
}
