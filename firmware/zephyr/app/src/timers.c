/*
 * A countdown timer and a stopwatch, drawn by the face (face.c) on the rings and the matrix.
 * - Timer: set over Bluetooth for N seconds. When it ends the face comes on, its ring flashes red
 *   and its sound plays every 8 s for 2 minutes; a press of the side button stops it. Unanswered,
 *   it clears itself 10 minutes after the end.
 * - Stopwatch: hold the side button a second (or over Bluetooth) to start it, hold again to stop
 *   it. Stopped, it stays shown 10 minutes, then clears itself.
 * Both are kept as wall-clock times in retained RAM, so they carry on through a reset or an update.
 * They need the time set.
 *
 * Timers service 3c0a1f50-..., characteristic ...1f51...: write {1, uint32 seconds} to start the
 * timer (0 cancels it), {2} to start the stopwatch (again: restart), {3} to stop it, {4} to clear
 * it, {5} to cancel or answer the timer, {6, n} to set the timer's sound (stock's sound n, 0xFF a
 * beep). Read 10 bytes: the timer's seconds left (uint32, 0 = none), flags (bit 0 timer, 1 ringing,
 * 2 stopwatch shown, 3 stopwatch running), the stopwatch's seconds (uint32), the timer's sound.
 * glance_timer.py does all of it.
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/bluetooth/gatt.h>
#include <zephyr/bluetooth/uuid.h>
#include <zephyr/init.h>
#include "face.h"
#include "retained.h"
#include "sound.h"
#include "timers.h"

#define TW_MAGIC 0x54574131u                 /* 'TWA1' */
#define RING_FOR_MS (2 * 60 * 1000)
#define RING_EVERY_MS 8000
#define KEEP_MS (10 * 60 * 1000)
#define MAX_TIMER_S (24 * 3600)
#define R RETAINED

static struct k_spinlock lock;
static struct timers_view tv;               /* under lock */
static uint8_t alarm_sound;                 /* stock's sound 0 until Greg picks one */

static void alarm_fn(struct k_work *w);
static K_WORK_DELAYABLE_DEFINE(alarm_work, alarm_fn);
static void expire_fn(struct k_work *w);
static K_WORK_DELAYABLE_DEFINE(expire_work, expire_fn);

static uint32_t tw_check(void)
{
	return ~(R->timer_end_s ^ R->timer_len_s ^ R->watch_start_s ^ R->watch_stop_s ^ R->tw_ms ^
		 R->tw_alarm ^ TW_MAGIC);
}

static void split(int64_t ms, uint32_t *s, uint32_t *rem)
{
	*s = ms > 0 ? (uint32_t)(ms / 1000) : 0;
	*rem = ms > 0 ? (uint32_t)(ms % 1000) : 0;
}

/* Under lock. */
static void save(void)
{
	uint32_t es, ems, ss, sms, ps, pms;

	split(tv.timer ? tv.timer_end_ms : 0, &es, &ems);
	split(tv.watch ? tv.watch_start_ms : 0, &ss, &sms);
	split(tv.watch && !tv.watch_running ? tv.watch_stop_ms : 0, &ps, &pms);
	R->tw_magic = 0;
	R->timer_end_s = es;
	R->timer_len_s = tv.timer_len_s;
	R->watch_start_s = ss;
	R->watch_stop_s = ps;
	R->tw_ms = ems | sms << 10 | pms << 20;
	R->tw_alarm = alarm_sound;
	R->tw_check = tw_check();
	R->tw_magic = TW_MAGIC;
}

/* When the next thing happens (an alarm, a sound, a clear), from now. Under lock. */
static void schedule(int64_t now)
{
	if (tv.timer) {
		int64_t at = tv.ringing ? now + RING_EVERY_MS : tv.timer_end_ms;

		if (tv.ringing && now - tv.timer_end_ms >= RING_FOR_MS) {
			at = tv.timer_end_ms + KEEP_MS;          /* quiet now; clear at 10 min */
		}
		k_work_reschedule(&alarm_work, K_MSEC(MAX(at - now, 0)));
	} else {
		k_work_cancel_delayable(&alarm_work);
	}
	if (tv.watch && !tv.watch_running) {
		k_work_reschedule(&expire_work, K_MSEC(MAX(tv.watch_stop_ms + KEEP_MS - now, 0)));
	} else {
		k_work_cancel_delayable(&expire_work);
	}
}

static void ring_sound(void)
{
	if (alarm_sound == 0xFF) {
		beep(300);
	} else {
		sound_play(alarm_sound);
	}
}

static void alarm_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	int64_t now;
	bool sound = false, wake = false;

	if (!face_unix_ms(&now)) {
		return;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);

	if (tv.timer && now >= tv.timer_end_ms) {
		if (now - tv.timer_end_ms >= KEEP_MS) {
			tv.timer = tv.ringing = false;          /* nobody answered: clear it */
			save();
		} else {
			wake = !tv.ringing;
			tv.ringing = true;
			sound = now - tv.timer_end_ms < RING_FOR_MS;
		}
	}
	schedule(now);
	k_spin_unlock(&lock, key);
	if (wake) {
		printk("timer: done\n");
		face_wake();
	}
	if (sound) {
		ring_sound();
	}
}

static void expire_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	int64_t now;

	if (!face_unix_ms(&now)) {
		return;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);

	if (tv.watch && !tv.watch_running && now - tv.watch_stop_ms >= KEEP_MS - 50) {
		tv.watch = false;
		save();
	}
	schedule(now);
	k_spin_unlock(&lock, key);
}

void timers_get(struct timers_view *v)
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	*v = tv;
	k_spin_unlock(&lock, key);
}

int timers_start(uint32_t seconds)
{
	int64_t now;

	if (!face_unix_ms(&now)) {
		return -EAGAIN;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);

	tv.timer = seconds > 0;
	tv.ringing = false;
	tv.timer_len_s = seconds;
	tv.timer_end_ms = now + (int64_t)seconds * 1000;
	save();
	schedule(now);
	k_spin_unlock(&lock, key);
	if (seconds) {
		face_wake();
	}
	printk("timer: %u s\n", seconds);
	return 0;
}

bool timers_answer(void)
{
	int64_t now = 0;
	bool had;

	face_unix_ms(&now);
	k_spinlock_key_t key = k_spin_lock(&lock);

	had = tv.timer && tv.ringing;
	if (had) {
		tv.timer = tv.ringing = false;
		save();
		schedule(now);
	}
	k_spin_unlock(&lock, key);
	return had;
}

static void cancel(void)
{
	int64_t now = 0;

	face_unix_ms(&now);
	k_spinlock_key_t key = k_spin_lock(&lock);

	tv.timer = tv.ringing = false;
	save();
	schedule(now);
	k_spin_unlock(&lock, key);
}

/* op: 2 start (restart), 3 stop, 4 clear, 0 toggle (the button's long press) */
int timers_watch(int op)
{
	int64_t now;

	if (!face_unix_ms(&now)) {
		return -EAGAIN;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);

	if (op == 0) {
		op = tv.watch && tv.watch_running ? 3 : 2;
	}
	bool changed = true;

	if (op == 2) {
		tv.watch = tv.watch_running = true;
		tv.watch_start_ms = now;
	} else if (op == 3 && tv.watch && tv.watch_running) {
		tv.watch_running = false;
		tv.watch_stop_ms = now;
	} else if (op == 4) {
		tv.watch = tv.watch_running = false;
	} else {
		changed = false;                /* stop with none running */
	}
	save();
	schedule(now);
	k_spin_unlock(&lock, key);
	if (changed) {
		printk("stopwatch: %s\n", op == 2 ? "started" : op == 3 ? "stopped" : "cleared");
	}
	if (op == 2) {
		face_wake();
	}
	return op;
}

void timers_resched(void)
{
	int64_t now;

	if (!face_unix_ms(&now)) {
		return;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);

	schedule(now);
	k_spin_unlock(&lock, key);
}

/* Back from retained RAM: after the time (face.c's restore, priority 90). */
static int timers_restore(void)
{
	int64_t now;

	alarm_sound = 0;
	if (R->tw_magic != TW_MAGIC || R->tw_check != tw_check() || !face_unix_ms(&now)) {
		return 0;
	}
	uint32_t ms = R->tw_ms;

	alarm_sound = (uint8_t)R->tw_alarm;
	if (R->timer_end_s) {
		tv.timer = true;
		tv.timer_len_s = R->timer_len_s;
		tv.timer_end_ms = (int64_t)R->timer_end_s * 1000 + (ms & 0x3FF);
		tv.ringing = now >= tv.timer_end_ms;
	}
	if (R->watch_start_s) {
		tv.watch = true;
		tv.watch_start_ms = (int64_t)R->watch_start_s * 1000 + (ms >> 10 & 0x3FF);
		tv.watch_running = R->watch_stop_s == 0;
		tv.watch_stop_ms = (int64_t)R->watch_stop_s * 1000 + (ms >> 20 & 0x3FF);
	}
	k_spinlock_key_t key = k_spin_lock(&lock);

	schedule(now);
	k_spin_unlock(&lock, key);
	printk("timers restored: timer %d, stopwatch %d\n", tv.timer, tv.watch);
	return 0;
}
SYS_INIT(timers_restore, APPLICATION, 91);

#define TW_SVC_UUID BT_UUID_128_ENCODE(0x3c0a1f50, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
#define TW_CHR_UUID BT_UUID_128_ENCODE(0x3c0a1f51, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
static const struct bt_uuid_128 tw_svc_uuid = BT_UUID_INIT_128(TW_SVC_UUID);
static const struct bt_uuid_128 tw_chr_uuid = BT_UUID_INIT_128(TW_CHR_UUID);

static ssize_t tw_write(struct bt_conn *conn, const struct bt_gatt_attr *attr, const void *buf,
			uint16_t len, uint16_t offset, uint8_t flags)
{
	const uint8_t *p = buf;
	int err = 0;

	if (offset != 0 || len < 1) {
		return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
	}
	switch (p[0]) {
	case 1:
		if (len != 5) {
			return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
		}
		if (sys_get_le32(p + 1) > MAX_TIMER_S) {
			return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
		}
		err = timers_start(sys_get_le32(p + 1));
		break;
	case 2: case 3: case 4:
		if (len != 1) {
			return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
		}
		err = timers_watch(p[0]) < 0 ? -EAGAIN : 0;
		break;
	case 5:
		if (len != 1) {
			return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
		}
		cancel();
		break;
	case 6: {
		if (len != 2) {
			return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
		}
		k_spinlock_key_t key = k_spin_lock(&lock);

		alarm_sound = p[1];
		save();
		k_spin_unlock(&lock, key);
		break;
	}
	default:
		return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
	}
	/* -EAGAIN: the time isn't set */
	return err ? BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED) : len;
}

static ssize_t tw_read(struct bt_conn *conn, const struct bt_gatt_attr *attr, void *buf,
		       uint16_t len, uint16_t offset)
{
	struct timers_view v;
	int64_t now = 0;
	uint8_t out[10];

	face_unix_ms(&now);
	timers_get(&v);
	int64_t left = v.timer ? v.timer_end_ms - now : 0;
	int64_t el = !v.watch ? 0 : (v.watch_running ? now : v.watch_stop_ms) - v.watch_start_ms;

	sys_put_le32(left > 0 ? (uint32_t)((left + 999) / 1000) : 0, out);
	out[4] = v.timer | v.ringing << 1 | v.watch << 2 | v.watch_running << 3;
	sys_put_le32(el > 0 ? (uint32_t)(el / 1000) : 0, out + 5);
	out[9] = alarm_sound;
	return bt_gatt_attr_read(conn, attr, buf, len, offset, out, sizeof(out));
}

BT_GATT_SERVICE_DEFINE(tw_svc,
	BT_GATT_PRIMARY_SERVICE(&tw_svc_uuid),
	BT_GATT_CHARACTERISTIC(&tw_chr_uuid.uuid, BT_GATT_CHRC_READ | BT_GATT_CHRC_WRITE,
			       BT_GATT_PERM_READ | BT_GATT_PERM_WRITE, tw_read, tw_write, NULL),
);
