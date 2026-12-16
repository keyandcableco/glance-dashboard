/*
 * A first clock face, until the hands' stepper works:
 * - Text matrix: the time, 12-hour, colon blinking each second ("--:--" until the time is set).
 * - Outer ring: the 12 hour marks, dim white, and a red seconds dot.
 * - Ring 1: a cyan minute hand. Inner ring: an amber hour hand.
 * The time comes over Bluetooth: write 6 bytes to the time characteristic, unix seconds (uint32,
 * little endian) then the UTC offset in minutes (int16), e.g. with glance_settime.py. The 32 kHz
 * crystal keeps it. It's saved once a second in retained RAM and taken back at boot, so a reset or
 * an update keeps it, behind by however long the reset took (a second or two; longer after an
 * update's swap) until it's set again. A power loss loses it. No pairing needed, like SMP here:
 * fine on the bench.
 * The hour-number LEDs light with the face (NUMBERS_LEVEL, through PWM1 in sound.c).
 * The face turns itself off after 10 minutes (battery); the side button turns it on again.
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/bluetooth/bluetooth.h>
#include <zephyr/bluetooth/gatt.h>
#include <zephyr/bluetooth/uuid.h>
#include "display.h"
#include "face.h"
#include "retained.h"
#include "sound.h"
#include <zephyr/init.h>

/* --- time ----------------------------------------------------------------------------------- */
static int64_t unix_ms_at_boot;        /* 0 = not set */
static int16_t utc_offset_min;
static struct k_spinlock time_lock;    /* written from the BT RX thread, read by the face */

bool face_local_time(uint32_t *sec_of_day)
{
	k_spinlock_key_t key = k_spin_lock(&time_lock);
	int64_t base = unix_ms_at_boot;
	int16_t off = utc_offset_min;

	k_spin_unlock(&time_lock, key);
	if (!base) {
		return false;
	}
	int64_t t = (base + k_uptime_get()) / 1000 + off * 60;

	*sec_of_day = (uint32_t)(((t % 86400) + 86400) % 86400);
	return true;
}

/* --- kept through a reset ------------------------------------------------------------------- */
#define TIME_MAGIC 0x54494D45u
#define R RETAINED

static uint32_t time_check(uint32_t s, uint32_t ms, int32_t off)
{
	return ~(s ^ (ms << 20) ^ (uint32_t)off ^ TIME_MAGIC);
}

static void time_save(struct k_timer *t)
{
	ARG_UNUSED(t);
	k_spinlock_key_t key = k_spin_lock(&time_lock);
	int64_t base = unix_ms_at_boot;
	int16_t off = utc_offset_min;

	if (base) {
		int64_t now = base + k_uptime_get();
		uint32_t s = (uint32_t)(now / 1000), ms = (uint32_t)(now % 1000);

		R->time_magic = 0;          /* not valid while half written */
		R->time_unix_s = s;
		R->time_ms = ms;
		R->time_utc_offset_min = off;
		R->time_check = time_check(s, ms, off);
		R->time_magic = TIME_MAGIC;
	}
	k_spin_unlock(&time_lock, key);
}
static K_TIMER_DEFINE(time_save_timer, time_save, NULL);

static int time_restore(void)
{
	uint32_t s = R->time_unix_s, ms = R->time_ms;
	int32_t off = R->time_utc_offset_min;

	if (R->time_magic == TIME_MAGIC && R->time_check == time_check(s, ms, off) &&
	    s >= 1700000000u && ms < 1000 && off >= -14 * 60 && off <= 14 * 60) {
		unix_ms_at_boot = (int64_t)s * 1000 + ms - k_uptime_get();
		utc_offset_min = (int16_t)off;
		printk("time restored from before the reset: %u (behind by the reset's length)\n", s);
	}
	k_timer_start(&time_save_timer, K_SECONDS(1), K_SECONDS(1));
	return 0;
}
SYS_INIT(time_restore, APPLICATION, 90);

/* Time service: 3c0a1f00-6d2e-4b8a-9c1d-5e7f8a9b0c1d, characteristic ...1f01... */
#define TIME_SVC_UUID BT_UUID_128_ENCODE(0x3c0a1f00, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
#define TIME_CHR_UUID BT_UUID_128_ENCODE(0x3c0a1f01, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
static const struct bt_uuid_128 time_svc_uuid = BT_UUID_INIT_128(TIME_SVC_UUID);
static const struct bt_uuid_128 time_chr_uuid = BT_UUID_INIT_128(TIME_CHR_UUID);

static ssize_t time_write(struct bt_conn *conn, const struct bt_gatt_attr *attr, const void *buf,
			  uint16_t len, uint16_t offset, uint8_t flags)
{
	const uint8_t *p = buf;

	if (offset != 0 || len != 6) {
		return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
	}
	uint32_t unix_s = sys_get_le32(p);
	int16_t off = (int16_t)sys_get_le16(p + 4);

	if (unix_s < 1700000000u || off < -14 * 60 || off > 14 * 60) {
		return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
	}
	k_spinlock_key_t key = k_spin_lock(&time_lock);

	unix_ms_at_boot = (int64_t)unix_s * 1000 - k_uptime_get();
	utc_offset_min = off;
	k_spin_unlock(&time_lock, key);
	time_save(NULL);
	printk("time set: %u, UTC offset %d min\n", unix_s, off);
	return len;
}

static ssize_t time_read(struct bt_conn *conn, const struct bt_gatt_attr *attr, void *buf,
			 uint16_t len, uint16_t offset)
{
	uint8_t v[6];
	k_spinlock_key_t key = k_spin_lock(&time_lock);
	int64_t base = unix_ms_at_boot;
	int16_t off = utc_offset_min;

	k_spin_unlock(&time_lock, key);
	sys_put_le32(base ? (uint32_t)((base + k_uptime_get()) / 1000) : 0, v);
	sys_put_le16((uint16_t)off, v + 4);
	return bt_gatt_attr_read(conn, attr, buf, len, offset, v, sizeof(v));
}

BT_GATT_SERVICE_DEFINE(time_svc,
	BT_GATT_PRIMARY_SERVICE(&time_svc_uuid),
	BT_GATT_CHARACTERISTIC(&time_chr_uuid.uuid, BT_GATT_CHRC_READ | BT_GATT_CHRC_WRITE,
			       BT_GATT_PERM_READ | BT_GATT_PERM_WRITE, time_read, time_write, NULL),
);

/* --- the face ------------------------------------------------------------------------------- */
/* 5x7 digits, one byte per column, bit 0 = top row. */
static const uint8_t digits[10][5] = {
	{0x3e, 0x41, 0x41, 0x41, 0x3e}, {0x00, 0x42, 0x7f, 0x40, 0x00},
	{0x42, 0x61, 0x51, 0x49, 0x46}, {0x21, 0x41, 0x45, 0x4b, 0x31},
	{0x18, 0x14, 0x12, 0x7f, 0x10}, {0x27, 0x45, 0x45, 0x45, 0x39},
	{0x3c, 0x4a, 0x49, 0x49, 0x30}, {0x01, 0x71, 0x09, 0x05, 0x03},
	{0x36, 0x49, 0x49, 0x49, 0x36}, {0x06, 0x49, 0x49, 0x29, 0x1e},
};
static const uint8_t dash[5] = {0x08, 0x08, 0x08, 0x08, 0x08};
#define COLON 0x36

static bool face_on;
static int64_t face_on_since;
#define FACE_ON_MS (10 * 60 * 1000)
#define NUMBERS_LEVEL 300              /* per mille */

/* Glyphs, always hh:mm cells: d >= 0 a digit, -1 a dash, -2 the colon, -3 a dark colon, -4 a
 * blank digit cell (the tens of a 1-digit hour), so nothing moves when the hour changes. */
static void draw_text(const int *g, int n)
{
	uint8_t cols[32] = {0};
	int x = 3;                          /* "12:34" is 25 columns: 3 left, 4 right */

	for (int i = 0; i < n; i++) {
		if (g[i] == -4) {               /* a blank digit cell */
			x += 6;
			continue;
		}
		if (g[i] <= -2) {
			cols[x++] = g[i] == -2 ? COLON : 0;
		} else {
			const uint8_t *glyph = g[i] < 0 ? dash : digits[g[i]];

			for (int c = 0; c < 5; c++) {
				cols[x++] = glyph[c];
			}
		}
		x++;
	}
	display_set_columns(cols);
}

/* The hands: drawn LED by LED, never cleared wholesale, since the scan reads the same buffer.
 * Moving a hand puts back what was under it (an hour mark or dark). */
struct hand {
	uint8_t ring, r, g, b;
	int pos;                     /* -1 = not drawn */
};
static struct hand hands[3] = {
	{0, 200, 0, 0, -1},          /* seconds, outer ring */
	{1, 0, 160, 200, -1},        /* minutes */
	{3, 255, 110, 0, -1},        /* hours, inner ring */
};

static void draw_background(unsigned int ring, unsigned int p)
{
	uint8_t v = 0;

	if (ring == 0 && p % 4 == 0) {
		v = p == 0 ? 70 : 40;    /* hour marks */
	}
	display_set_ring(ring, p, v, v, v);
}

static void hand_move(struct hand *h, int pos)
{
	if (h->pos == pos) {
		return;
	}
	if (h->pos >= 0) {
		draw_background(h->ring, h->pos);
	}
	h->pos = pos;
	if (pos >= 0) {
		display_set_ring(h->ring, pos, h->r, h->g, h->b);
	}
}

static void face_clear(void)
{
	display_clear();
	for (unsigned int p = 0; p < 48; p += 4) {
		draw_background(0, p);
	}
	for (int i = 0; i < ARRAY_SIZE(hands); i++) {
		hands[i].pos = -1;
	}
}

static void face_draw(void)
{
	uint32_t sod;

	if (!face_local_time(&sod)) {
		int g[] = {-1, -1, -2, -1, -1};

		draw_text(g, ARRAY_SIZE(g));
		return;
	}
	unsigned int h = sod / 3600, m = sod / 60 % 60, s = sod % 60;
	unsigned int h12 = h % 12 ? h % 12 : 12;
	int g[5], n = 0;

	g[n++] = h12 >= 10 ? (int)(h12 / 10) : -4;
	g[n++] = h12 % 10;
	g[n++] = s % 2 ? -3 : -2;
	g[n++] = m / 10;
	g[n++] = m % 10;
	draw_text(g, n);

	hand_move(&hands[0], s * 48 / 60);
	hand_move(&hands[1], (m * 60 + s) * 48 / 3600);
	hand_move(&hands[2], ((h % 12) * 60 + m) * 48 / 720);
}

static void face_tick(struct k_work *w)
{
	struct k_work_delayable *dw = k_work_delayable_from_work(w);

	if (!face_on) {
		return;
	}
	if (k_uptime_get() - face_on_since > FACE_ON_MS) {
		face_stop();
		printk("face off after 10 min\n");
		return;
	}
	face_draw();
	/* next whole second */
	k_spinlock_key_t key = k_spin_lock(&time_lock);
	int64_t now = unix_ms_at_boot + k_uptime_get();

	k_spin_unlock(&time_lock, key);

	k_work_reschedule(dw, K_MSEC(1000 - (int)(((now % 1000) + 1000) % 1000) + 5));
}
static K_WORK_DELAYABLE_DEFINE(face_work, face_tick);

int face_start(void)
{
	face_clear();
	face_draw();
	int err = display_scan_start();

	face_on = err == 0;
	face_on_since = k_uptime_get();
	numbers_set(face_on ? NUMBERS_LEVEL : 0);
	if (face_on) {
		k_work_reschedule(&face_work, K_MSEC(100));
	}
	return err;
}

void face_stop(void)
{
	face_on = false;
	k_work_cancel_delayable(&face_work);
	display_scan_stop();
	numbers_set(0);
}

void face_toggle(void)
{
	if (face_on && display_scanning()) {
		face_stop();
	} else {
		face_start();           /* also after the probe or a fault stopped the scan */
	}
	printk("face %s\n", face_on ? "on" : "off");
}
