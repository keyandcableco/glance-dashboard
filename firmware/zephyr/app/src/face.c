/*
 * The clock face, drawn twenty times a second while the display is on:
 * - Text matrix: the time, 12-hour, colon blinking each second ("--:--" until the time is set);
 *   while a timer runs its time left, while a stopwatch shows its count (m:ss, h:mm from an hour);
 *   both: each in turn, 4 s apiece. An ended timer blinks 0:00.
 * - Outer ring: the 12 hour marks, dim white, and a red seconds sweep with a tail, moving smoothly.
 * - Ring 1: the timer, green (amber in the last 5 minutes, red in the last one), an arc from where
 *   the minute hand is now to where it will be when the timer ends, that end bright. Flashing red
 *   once it has ended (timers.c).
 * - Ring 2: the stopwatch, blue, from where the minute hand stood at its start (a white mark) to
 *   where it is now; dimmer once stopped. Past an hour, the whole ring.
 * - On the hour, 8:00 to 21:00: a rainbow runs round every ring for 4 seconds.
 * - Inner ring: breathing in the colour of the oldest unread message (messages.c), which scrolls
 *   across the matrix when it comes and again in turn every few seconds; else a steady status glow
 *   if the bridge set one.
 * The hands themselves show the time (hands.c), so the rings no longer draw an hour and a minute
 * hand. The rings' and hour numbers' brightness follows the room's light (sensors.c, AIN2), or is
 * set over Bluetooth, as is the display's on/off (messages.c). The text matrix isn't dimmed yet.
 * The time comes over Bluetooth: write 6 bytes to the time characteristic, unix seconds (uint32,
 * little endian) then the UTC offset in minutes (int16), e.g. with glance_settime.py. The 32 kHz
 * crystal keeps it. It's saved once a second in retained RAM and taken back at boot, so a reset or
 * an update keeps it, behind by however long the reset took (a second or two; longer after an
 * update's swap) until it's set again. A power loss loses it. No pairing needed, like SMP here:
 * fine on the bench.
 * The hour-number LEDs light with the face (NUMBERS_LEVEL, through PWM1 in sound.c).
 * On battery the face turns itself off 10 minutes after it came on, unless a timer, a running
 * stopwatch or an unread message is on it; plugged in (sensors.c), it stays on. The side button
 * turns it off and on.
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
#include "sensors.h"
#include "sound.h"
#include "timers.h"
#include "messages.h"
#include "shows.h"
#include <stdlib.h>
#include <string.h>
#include <zephyr/init.h>

/* --- time ----------------------------------------------------------------------------------- */
static int64_t unix_ms_at_boot;        /* 0 = not set */
static int16_t utc_offset_min;
static struct k_spinlock time_lock;    /* written from the BT RX thread, read by the face */

bool face_unix_ms(int64_t *ms)
{
	k_spinlock_key_t key = k_spin_lock(&time_lock);
	int64_t base = unix_ms_at_boot;

	k_spin_unlock(&time_lock, key);
	if (!base) {
		return false;
	}
	*ms = base + k_uptime_get();
	return true;
}

static bool face_now(int64_t *ms, int64_t *off_ms)
{
	k_spinlock_key_t key = k_spin_lock(&time_lock);
	int64_t base = unix_ms_at_boot;
	int16_t off = utc_offset_min;

	k_spin_unlock(&time_lock, key);
	*ms = base + k_uptime_get();
	*off_ms = (int64_t)off * 60000;
	return base != 0;
}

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
	timers_resched();               /* their ends are wall-clock times: due at new uptimes */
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

/* This tick's matrix, sent to the display once at the end of face_draw: drawn straight to the
   display, the time or a message showed for the few ms before a show's name replaced it. */
static uint8_t matrix[32];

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
	memcpy(matrix, cols, sizeof(matrix));
}


static bool face_on;
static int64_t face_on_since;
#define FACE_ON_MS (10 * 60 * 1000)
#define NUMBERS_LEVEL 300              /* per mille */
#define TICK_MS 50
#define FULL (48 * 256)                /* once round a ring, in 1/256 of an LED */
#define TAIL 6                         /* the seconds sweep's tail, in LEDs */

static uint8_t rings[4][48][3];
#define BRIGHTNESS_MAX 0x80            /* stock's own level isn't known; 0x80 is what we've run */
static uint8_t brightness = BRIGHTNESS_MAX;   /* the rings' global brightness (display.c) */

static unsigned int numbers_level(void);
static bool bright_auto = true;        /* follow the light sensor; off once set over Bluetooth */

/* The light sensor's mV (AIN2) to a brightness: dark room 6, lamp-lit about 90, daylight 128. */
static uint8_t light_to_brightness(int mv)
{
	static const int16_t pts[][2] = { {4, 6}, {8, 12}, {15, 20}, {25, 30}, {40, 42}, {60, 56},
					  {90, 72}, {130, 88}, {200, 104}, {300, 118}, {400, 128} };

	if (mv <= pts[0][0]) {
		return pts[0][1];
	}
	for (int i = 1; i < ARRAY_SIZE(pts); i++) {
		if (mv <= pts[i][0]) {
			return pts[i - 1][1] + (mv - pts[i - 1][0]) * (pts[i][1] - pts[i - 1][1]) /
			       (pts[i][0] - pts[i - 1][0]);
		}
	}
	return BRIGHTNESS_MAX;
}

static void set_brightness(uint8_t gb)
{
	brightness = MIN(gb, BRIGHTNESS_MAX);
	if (display_set_brightness(brightness) != 0 && face_on) {
		face_stop();
	}
	if (face_on) {
		numbers_set(numbers_level());
	}
}

/* Every 2 s: follow the light, past a small dead band so it doesn't hunt. */
static void auto_brightness(void)
{
	int mv = sensors_light_mv();

	if (!bright_auto || mv < 0) {
		return;
	}
	int want = light_to_brightness(mv);

	if (abs(want - brightness) >= 3 + brightness / 10) {
		set_brightness((uint8_t)want);
	}
}

static unsigned int numbers_level(void)
{
	return MIN(1000u, NUMBERS_LEVEL * (brightness + 1u) / 129u);
}

static void add(uint8_t *c, uint8_t r, uint8_t g, uint8_t b, int k)   /* k: 0..256 */
{
	c[0] = MAX(c[0], r * k / 256);
	c[1] = MAX(c[1], g * k / 256);
	c[2] = MAX(c[2], b * k / 256);
}

static int overlap(int a0, int a1, int b0, int b1)
{
	int v = MIN(a1, b1) - MAX(a0, b0);

	return v > 0 ? v : 0;
}

static int wrap(int64_t v, int64_t m)
{
	return (int)(((v % m) + m) % m);
}

/* An arc clockwise from p0, len long (1/256 LED units), its ends soft. */
static void arc(unsigned int ring, int p0, int len, uint8_t r, uint8_t g, uint8_t b)
{
	for (int i = 0; i < 48; i++) {
		int d = wrap(i * 256 - p0, FULL);    /* LED i's centre, clockwise from p0 */
		int k = overlap(d - 128, d + 128, 0, len) + overlap(d - 128, d + 128, FULL, FULL + len);

		if (k) {
			add(rings[ring][i], r, g, b, MIN(k, 256));
		}
	}
}

static void dot(unsigned int ring, int p, uint8_t r, uint8_t g, uint8_t b)
{
	arc(ring, p - 128, 256, r, g, b);
}

/* A head at p with a fading tail behind it. */
static void sweep(unsigned int ring, int p, uint8_t r, uint8_t g, uint8_t b)
{
	for (int i = 0; i < 48; i++) {
		int d = wrap(p - i * 256, FULL);     /* how far the head is past LED i */

		if (d > FULL / 2) {
			d -= FULL;
		}
		int k = d < -256 ? 0 : d < 0 ? 256 + d : d < TAIL * 256 ? 256 - d / TAIL : 0;

		if (k) {
			add(rings[ring][i], r, g, b, k);
		}
	}
}

/* Where the minute hand is at local time t (ms), in 1/256 LED. */
static int minute_pos(int64_t t)
{
	return (int)((int64_t)wrap(t, 3600000) * FULL / 3600000);
}

static int arc_len(int64_t ms)
{
	return ms >= 3600000 ? FULL : ms <= 0 ? 0 : (int)(ms * FULL / 3600000);
}

/* --- messages (messages.c) on the matrix and the inner ring --- */
#define COL_MS 45                      /* scrolling: a column every 45 ms */
#define SHOW_MS 3000                   /* one that fits stands still this long */
#define GAP_MS 5000                    /* then the time (or a timer) this long, then the next */
static int msg_i;
static bool msg_showing;
static int64_t msg_t0;
static uint32_t msg_gen;

/* off: columns scrolled in from the right; -1 = centred */
static void draw_message(const struct message *m, int off)
{
	uint8_t cols[32] = {0};
	int x = off < 0 ? (32 - (m->width - 1)) / 2 : 32 - off;

	for (int i = 0; i < m->len && x < 32; i++) {
		const uint8_t *g = glyph_cols(m->text[i]);
		unsigned int w = glyph_width(m->text[i]);

		for (unsigned int c = 0; c < w; c++, x++) {
			if (x >= 0 && x < 32) {
				cols[x] = g[c];
			}
		}
		x++;
	}
	memcpy(matrix, cols, sizeof(matrix));
}

/* A show's name on the matrix: centred, or scrolling when it's too wide. */
static void draw_label(const char *s, int64_t t)
{
	struct message m = {0};

	for (; *s && m.len < MSG_LEN; s++) {
		m.text[m.len++] = *s;
		m.width += glyph_width(*s) + 1;
	}
	draw_message(&m, m.width <= 33 ? -1 : (int)((t / COL_MS) % (m.width + 32)));
}

/* True if a message has the matrix now. */
static bool draw_messages(int64_t up)
{
	uint32_t gen;
	int n = messages_count(&gen);
	struct message m;

	if (n == 0) {
		msg_showing = false;
		msg_gen = gen;
		return false;
	}
	if (gen != msg_gen) {                  /* a new one: on now */
		msg_gen = gen;
		msg_i = n - 1;
		msg_showing = true;
		msg_t0 = up;
	} else if (!msg_showing && up - msg_t0 >= GAP_MS) {
		msg_i = (msg_i + 1) % n;
		msg_showing = true;
		msg_t0 = up;
	}
	if (!msg_showing || !messages_get(msg_i % n, &m)) {
		return false;
	}
	bool fits = m.width <= 33;
	int64_t t = up - msg_t0, dur = fits ? SHOW_MS : (int64_t)(m.width + 32) * COL_MS;

	if (t >= dur) {
		msg_showing = false;
		msg_t0 = up;
		return false;
	}
	draw_message(&m, fits ? -1 : (int)(t / COL_MS));
	return true;
}

/* The inner ring: breathing in the oldest message's colour, else the steady status glow. */
static void draw_inner(int64_t up)
{
	struct message m;
	uint8_t c[3];
	int k = 256;

	if (messages_get(0, &m)) {
		int ph = (int)(up % 2400), tri = ph < 1200 ? ph : 2400 - ph;

		c[0] = m.r;
		c[1] = m.g;
		c[2] = m.b;
		k = 40 + tri * 216 / 1200;
	} else {
		messages_glow(c);
		k = 110;
	}
	for (int i = 0; i < 48; i++) {
		add(rings[3][i], c[0], c[1], c[2], k);
	}
}

/* The button: answers the message on show, or the oldest. */
bool face_answer(void)
{
	int n = messages_count(NULL);

	if (n == 0) {
		return false;
	}
	int i = msg_showing ? msg_i % n : 0;

	messages_answer(i);
	msg_i = i - 1;                          /* the next one in turn is the one after it */
	msg_showing = false;
	msg_t0 = k_uptime_get() - GAP_MS + 1500;
	return true;
}

/* --- on the hour, 8:00 to 21:00 (the chime's hours): a rainbow round every ring, 4 s --- */
#define SHOW_LEN_MS 4000
#define SHOW_FIRST_HOUR 8
#define SHOW_LAST_HOUR 21

static void hue(int h, uint8_t *c)            /* h: 0..1535 round the colour wheel */
{
	int x = h % 256, sector = (h / 256) % 6;
	uint8_t up = x, down = 255 - x;
	const uint8_t v[6][3] = { {255, up, 0}, {down, 255, 0}, {0, 255, up},
				  {0, down, 255}, {up, 0, 255}, {255, 0, down} };

	c[0] = v[sector][0];
	c[1] = v[sector][1];
	c[2] = v[sector][2];
}

static void draw_hour_show(int64_t t)
{
	int k = t < 500 ? (int)t * 256 / 500 : t > SHOW_LEN_MS - 800 ?
		(int)(SHOW_LEN_MS - t) * 256 / 800 : 256;

	for (unsigned int r = 0; r < 4; r++) {
		for (unsigned int i = 0; i < 48; i++) {
			uint8_t c[3];

			hue((int)(i * 1536 / 48 + r * 192 + t * 1536 / 1500), c);
			add(rings[r][i], c[0], c[1], c[2], k * 3 / 4);
		}
	}
}

/* m:ss, or h:mm from an hour */
static void draw_count(uint32_t s)
{
	unsigned int a = s >= 3600 ? MIN(s / 3600, 99) : s / 60, b = s >= 3600 ? s / 60 % 60 : s % 60;
	int g[5] = { a >= 10 ? (int)(a / 10) : -4, a % 10, -2, b / 10, b % 10 };

	draw_text(g, ARRAY_SIZE(g));
}

/* Draws it all; true while something on it should keep it on. */
static bool face_draw(void)
{
	int64_t now, off;
	bool set = face_now(&now, &off);
	struct timers_view tv;

	memset(rings, 0, sizeof(rings));
	for (unsigned int p = 0; p < 48; p += 4) {
		uint8_t v = p == 0 ? 70 : 40;    /* hour marks */

		rings[0][p][0] = rings[0][p][1] = rings[0][p][2] = v;
	}
	timers_get(&tv);
	int64_t up = k_uptime_get();

	draw_inner(up);
	bool rang = false;

	if (!set) {
		int g[] = {-1, -1, -2, -1, -1};

		if (!draw_messages(up)) {
			draw_text(g, ARRAY_SIZE(g));
		}
		tv.timer = tv.watch = false;
	} else {
		int64_t local = now + off;

		sweep(0, (int)((int64_t)wrap(local, 60000) * FULL / 60000), 255, 0, 0);

		int64_t into_hour = wrap(local, 3600000);
		unsigned int hour = (unsigned int)wrap(local / 3600000, 24);

		if (into_hour < SHOW_LEN_MS && hour >= SHOW_FIRST_HOUR && hour <= SHOW_LAST_HOUR) {
			draw_hour_show(into_hour);
		}

		int64_t left = tv.timer ? tv.timer_end_ms - now : 0;
		int64_t el = !tv.watch ? 0 :
			     (tv.watch_running ? now : tv.watch_stop_ms) - tv.watch_start_ms;
		bool blink = (now / 250) % 2;

		if (tv.timer && (tv.ringing || left <= 0)) {
			if (blink) {
				arc(1, 0, FULL, 255, 0, 0);
			}
		} else if (tv.timer) {
			uint8_t r = left <= 60000 ? 255 : left <= 300000 ? 255 : 0;
			uint8_t g = left <= 60000 ? 0 : left <= 300000 ? 110 : 200;
			uint8_t b = left <= 300000 ? 0 : 50;

			arc(1, minute_pos(local), arc_len(left), r / 3, g / 3, b / 3);
			dot(1, minute_pos(local + left), r, g, b);
		}
		if (tv.watch) {
			int k = tv.watch_running ? 256 : 110;
			int start = minute_pos(tv.watch_start_ms + off);

			arc(2, start, arc_len(el), 0, 60 * k / 256, 255 * k / 256);
			dot(2, start, 200 * k / 256, 200 * k / 256, 200 * k / 256);
		}

		rang = tv.timer && (tv.ringing || left <= 0);
		bool show_timer = tv.timer && (!tv.watch || (up / 4000) % 2 == 0);

		if (rang) {
			if (blink) {
				draw_count(0);
			} else {
				int g[] = {-4, -4, -3, -4, -4};

				draw_text(g, ARRAY_SIZE(g));
			}
		} else if (draw_messages(up)) {
			/* a message has the matrix */
		} else if (show_timer) {
			draw_count((uint32_t)((left + 999) / 1000));
		} else if (tv.watch) {
			draw_count(el > 0 ? (uint32_t)(el / 1000) : 0);
		} else {
			uint32_t sod = (uint32_t)wrap(local / 1000, 86400);
			unsigned int h = sod / 3600, m = sod / 60 % 60, s = sod % 60;
			unsigned int h12 = h % 12 ? h % 12 : 12;
			int g[5] = { h12 >= 10 ? (int)(h12 / 10) : -4, h12 % 10, s % 2 ? -3 : -2, m / 10,
				     m % 10 };

			draw_text(g, ARRAY_SIZE(g));
		}
	}
	const char *label;
	bool show = shows_draw(up, rings, &label);     /* a light show takes the rings */
	bool words = shows_draw_text(up, rings);       /* words over the top half */

	if (label && !rang) {
		draw_label(label, up);
	}
	display_set_columns(matrix);   /* once, when it's settled: the scan shows any write at once */
	for (unsigned int r = 0; r < 4; r++) {
		for (unsigned int i = 0; i < 48; i++) {
			display_set_ring(r, i, rings[r][i][0], rings[r][i][1], rings[r][i][2]);
		}
	}
	return tv.timer || (tv.watch && tv.watch_running) || messages_count(NULL) > 0 || show || words;
}

static void face_tick(struct k_work *w)
{
	struct k_work_delayable *dw = k_work_delayable_from_work(w);

	if (!face_on) {
		return;
	}
	static bool was_busy;
	static unsigned int ticks;
	bool busy = face_draw();

	if (++ticks % (2000 / TICK_MS) == 0) {
		auto_brightness();
	}

	if (was_busy && !busy) {
		face_on_since = k_uptime_get();  /* answered or done: another 10 minutes from now */
	}
	was_busy = busy;
	if (!busy && !sensors_plugged() && k_uptime_get() - face_on_since > FACE_ON_MS) {
		face_stop();
		printk("face off after 10 min on battery\n");
		return;
	}
	k_work_reschedule(dw, K_MSEC(TICK_MS));
}
static K_WORK_DELAYABLE_DEFINE(face_work, face_tick);

int face_start(void)
{
	int mv = sensors_light_mv();

	if (bright_auto && mv >= 0) {
		brightness = light_to_brightness(mv);   /* sent with the scan's start, below */
		display_set_brightness(brightness);
	}
	display_clear();
	face_draw();
	int err = display_scan_start();

	face_on = err == 0;
	face_on_since = k_uptime_get();
	numbers_set(face_on ? numbers_level() : 0);
	if (face_on) {
		k_work_reschedule(&face_work, K_MSEC(TICK_MS));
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

bool face_showing(void)
{
	return face_on && display_scanning();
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

/* On the system work queue, like the button and the face's own tick. */
static void wake_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	if (face_on && display_scanning()) {
		face_on_since = k_uptime_get();
	} else {
		face_start();
	}
}
static K_WORK_DEFINE(wake_work, wake_fn);

void face_wake(void)
{
	k_work_submit(&wake_work);
}

/* Over Bluetooth (messages.c): on 1 / off 0 / -1 as is; brightness 0..255 or -1 as is. */
static atomic_t ctl_on = ATOMIC_INIT(-1), ctl_gb = ATOMIC_INIT(-1);

static void ctl_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	int on = (int)atomic_set(&ctl_on, -1), gb = (int)atomic_set(&ctl_gb, -1);

	if (gb == 0xFF) {
		bright_auto = true;
		auto_brightness();
		printk("brightness: auto\n");
	} else if (gb >= 0) {
		bright_auto = false;
		set_brightness((uint8_t)gb);
		printk("brightness %u\n", brightness);
	}
	if (on == 1 && !(face_on && display_scanning())) {
		face_start();
	} else if (on == 0 && face_on) {
		face_stop();
	}
}
static K_WORK_DEFINE(ctl_work, ctl_fn);

void face_control(int on, int gb)
{
	if (on >= 0) {
		atomic_set(&ctl_on, on);
	}
	if (gb >= 0) {
		atomic_set(&ctl_gb, gb);
	}
	k_work_submit(&ctl_work);
}
