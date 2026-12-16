/*
 * Glance Clock, first Zephyr app: proves the board file on the family clock.
 * - The stock watchdog is fed by the board itself (boards/.../wdt_feed.c), in MCUboot and here.
 * - Three beeps at start, one per side-button press (sound.c, stock's sound path); stock's WAV
 *   sounds play from the external flash, and an hourly chime if one is set (glance_sound.py).
 * - Checks the external flash answers with its JEDEC ID and reads its first bytes (read only).
 * - Logs over RTT: reset reason, the 32 kHz clock source, uptime every 10 s.
 * - Bluetooth: advertises as "Glance Z" and takes firmware updates over SMP (mcumgr, or
 *   glance_update.py); MCUboot checks our signature. A new image runs once as a test and stays
 *   only if it confirms itself, which this app does after a minute with Bluetooth up and the
 *   heartbeat fresh; unconfirmed at 2 minutes, it resets and MCUboot swaps the old one back
 *   (health.c, which also runs the watchdog).
 * - The LED display shows the clock face (face.c): a seconds sweep, a countdown timer and a
 *   stopwatch on the rings (timers.c, glance_timer.py). The side button turns it off and on, or
 *   answers a ringing timer; held a second it starts or stops the stopwatch.
 *   Set the time over Bluetooth with glance_settime.py.
 * - The hands step to the time (hands.c), once told where they point with glance_hands.py.
 * - The analog inputs and the charger's lines are read every 2 s (sensors.c, glance_sensors.py).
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
#include "face.h"
#include "sound.h"
#include "health.h"
#include "timers.h"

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

/* --- side button (gpio-keys debounces it) -------------------------------------------------------- */
/* A press: turns the face on if it's off; on, it answers a ringing timer, else a message, else
 * turns the face off. Held a second: starts or stops
 * the stopwatch (two short beeps start it, a short and a long one stop it, a low buzz: no time). */
#define LONG_MS 1000
static atomic_t presses;
static int64_t pressed_at;
static void press_work_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	beep(60);
	if (!face_showing()) {
		face_toggle();                  /* off: a press only turns it on, answering nothing */
	} else if (!timers_answer() && !face_answer()) {
		face_toggle();
	}
}
K_WORK_DEFINE(press_work, press_work_fn);

static void long_work_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	int op = timers_watch(0);

	if (op < 0) {
		beep(400);
		return;
	}
	beep(40);
	k_msleep(80);
	beep(op == 2 ? 40 : 200);
}
K_WORK_DELAYABLE_DEFINE(long_work, long_work_fn);

static void on_input(struct input_event *evt, void *user_data)
{
	ARG_UNUSED(user_data);
	if (evt->type != INPUT_EV_KEY || evt->code != INPUT_KEY_0) {
		return;
	}
	if (evt->value) {
		atomic_inc(&presses);
		pressed_at = k_uptime_get();
		k_work_reschedule(&long_work, K_MSEC(LONG_MS));
	} else if (k_uptime_get() - pressed_at < LONG_MS) {
		k_work_cancel_delayable(&long_work);    /* a short press */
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

	/* Keep a new image only once it has run a minute with Bluetooth up (below), so an update can
	 * always be retried; health.c resets an image still unconfirmed at 2 minutes. */
	bool bt_up = bluetooth_start() == 0;
	bool confirmed = boot_is_img_confirmed();

	rec.stage = 5;
	if (confirmed) {
		health_confirmed();
	}
	printk("bluetooth %s; image %s\n", bt_up ? "up" : "FAILED",
	       confirmed ? "confirmed" : "on test, confirms after a healthy minute");

	/* LED bus: blanked, then driven by hand over SWD through the probe mailbox (display.c). */
	int derr = display_init();

	printk("display: blanked (%d), probe mailbox at %p\n", derr, display_probe_mailbox());
	printk("display: clock face (%d)\n", face_start());
	display_probe_start();

	rec.stage = 7;
	for (int n = 1;; n++) {
		k_msleep(1000);
		if (!confirmed && bt_up && k_uptime_get() >= 60 * 1000 && health_ok()) {
			rec.confirm_rc = boot_write_img_confirmed();
			confirmed = rec.confirm_rc == 0;
			if (confirmed) {
				health_confirmed();
			}
			rec.stage = 6;
			printk("image %s (%d)\n", confirmed ? "confirmed: MCUboot keeps it" :
			       "NOT confirmed", rec.confirm_rc);
		}
		if (n % 10 == 0) {
			printk("up %lld s, %ld presses, LFCLKSTAT 0x%x\n", k_uptime_get() / 1000,
			       (long)atomic_get(&presses), NRF_CLOCK->LFCLKSTAT);
		}
	}
	return 0;
}
