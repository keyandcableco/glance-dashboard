/*
 * The hands. One Lavet-type stepper (motor A in stock's code): its coil sits between P0.28 and
 * P0.30, and each step is a 35 ms pulse with the polarity flipped from the last one (one end high,
 * the other low), then both low. Stock's tick is 35 ms on, 35 ms off. As stock counts, and as seen
 * on the family clock once reassembled (2026-12-15, the minute hand 18 degrees a minute at 3 steps
 * per 10 s): each step turns the minute hand 1 degree, 360 an hour, 4320 per 12 hours, one step
 * every 10 s. (An earlier bench reading of 1080 an hour is believed to be the hands slipping on
 * their shafts before they were pressed on firmly; then lone steps also stalled with the face on.
 * Lone steps every 10 s with the hands pressed on firmly are still to be watched for an hour; if
 * they miss, set BURST back to 3 every 30 s.) The gearing turns the hour hand with it. The second coil
 * (P0.16/P0.17, motor B in stock's code) moved nothing on the bench, and this file leaves it
 * alone.
 *
 * No homing yet: stock's IR sensor (emitter P0.14, receiver P0.31) didn't show a home mark on the
 * bench, and its emitter switched on during steps stopped the motor. So the position is set by
 * hand: write where the hands point now (minutes past 12:00, 0..719) to the hands characteristic,
 * e.g. glance_hands.py 12:00. The position lives in retained RAM (retained.h): it survives a reset
 * and an update, not a power loss; a checked copy, so a lost position reads as unknown and the
 * hands wait to be told again.
 *
 * The hands run forward only. When they're ahead of the time by under 15 minutes they wait;
 * otherwise they run forward round to it without pause (at most 4320 steps, about 5 minutes), then
 * go back to a step every 10 s.
 *
 * The characteristic needs no pairing, like the time one and SMP: fine on the bench, not for a
 * clock anyone can walk up to.
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/bluetooth/bluetooth.h>
#include <zephyr/bluetooth/gatt.h>
#include <zephyr/bluetooth/uuid.h>
#include <nrfx.h>
#include "face.h"
#include "retained.h"

#define PIN_COIL_A 28
#define PIN_COIL_B 30
#define PIN_IR_EMITTER 14
#define STEPS_12H 4320u
#define STEPS_PER_MIN 6u                    /* 360 an hour: 1 degree of the minute hand */
#define PULSE_MS 35
#define REST_MS 35
#define BURST 1                             /* steps at a time, every 10 s */
#define WAIT_AHEAD (15u * STEPS_PER_MIN)    /* ahead by less than this: wait, don't run round */
#define UNKNOWN 0xFFFFu
#define PIN_CNF_OUT_HIGH_DRIVE ((GPIO_PIN_CNF_DIR_Output << GPIO_PIN_CNF_DIR_Pos) | \
				(GPIO_PIN_CNF_INPUT_Disconnect << GPIO_PIN_CNF_INPUT_Pos) | \
				(GPIO_PIN_CNF_DRIVE_H0H1 << GPIO_PIN_CNF_DRIVE_Pos))

/* In retained RAM: the position in steps from 12:00, 0..4319. */
#define POS_MAGIC 0x484E4432u               /* 'HND2': steps of 1/4320; older records read unknown */
#define R RETAINED
/* Which coil end the next pulse drives, kept apart from pos so setting the hands doesn't change it:
 * a pulse with the same polarity as the last one doesn't move a Lavet motor. Flipped before each
 * pulse, so a reset mid-pulse can't repeat it. Only the hands thread touches it. */
#define COIL_MARK 0xC0110000u
static struct k_spinlock lock;
static atomic_t stepping;

static uint32_t pos_get(void)
{
	k_spinlock_key_t key = k_spin_lock(&lock);
	uint32_t pos = R->hands_pos;
	uint32_t p = (R->hands_magic == POS_MAGIC && R->hands_check == ~pos && pos < STEPS_12H) ?
		     pos : UNKNOWN;

	k_spin_unlock(&lock, key);
	return p;
}

static void pos_set(uint32_t p)
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	R->hands_pos = p;
	R->hands_check = ~p;
	R->hands_magic = POS_MAGIC;
	k_spin_unlock(&lock, key);
}

/* Steps from 12:00 for the time now, or UNKNOWN when the time isn't set. */
static uint32_t target_get(void)
{
	uint32_t sod;

	if (!face_local_time(&sod)) {
		return UNKNOWN;
	}
	return (sod % 43200u) / 10u;
}

static void coils_off(void)
{
	NRF_P0->OUTCLR = (1u << PIN_COIL_A) | (1u << PIN_COIL_B);
}

static void step_once(void)
{
	uint32_t cn = R->coil_next;
	uint32_t c = (cn & ~1u) == COIL_MARK ? cn & 1u : 0u;

	R->coil_next = COIL_MARK | (c ^ 1u);
	NRF_P0->OUTSET = 1u << (c ? PIN_COIL_B : PIN_COIL_A);
	k_msleep(PULSE_MS);
	coils_off();
	k_msleep(REST_MS);
}

static void hands_thread(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);

	coils_off();
	NRF_P0->OUTCLR = 1u << PIN_IR_EMITTER;
	NRF_P0->PIN_CNF[PIN_COIL_A] = PIN_CNF_OUT_HIGH_DRIVE;
	NRF_P0->PIN_CNF[PIN_COIL_B] = PIN_CNF_OUT_HIGH_DRIVE;
	NRF_P0->PIN_CNF[PIN_IR_EMITTER] = PIN_CNF_OUT_HIGH_DRIVE;

	uint32_t p = pos_get();

	if (p == UNKNOWN) {
		printk("hands: position unknown, waiting to be told where they point\n");
	} else {
		printk("hands: at step %u (%u:%02u)\n", p, p / 360 ? p / 360 : 12, p / 6 % 60);
	}
	for (;;) {
		p = pos_get();
		uint32_t t = target_get();

		if (p == UNKNOWN || t == UNKNOWN) {
			atomic_set(&stepping, 0);
			k_msleep(500);
			continue;
		}
		uint32_t behind = (t + STEPS_12H - p) % STEPS_12H;

		if (behind == 0 || behind > STEPS_12H - WAIT_AHEAD) {
			atomic_set(&stepping, 0);
			k_msleep(250);
			continue;
		}
		/* Start only with a whole burst to make; once started, run until caught up. */
		if (!atomic_get(&stepping)) {
			if (behind < BURST) {
				k_msleep(250);
				continue;
			}
			if (behind > BURST) {
				printk("hands: running %u steps from %u to %u\n", behind, p, t);
			}
		}
		atomic_set(&stepping, 1);
		step_once();
		/* Only count it if nobody re-set the position meanwhile. */
		k_spinlock_key_t key = k_spin_lock(&lock);

		if (R->hands_magic == POS_MAGIC && R->hands_pos == p) {
			uint32_t n = (p + 1) % STEPS_12H;

			R->hands_pos = n;
			R->hands_check = ~n;
		}
		k_spin_unlock(&lock, key);
	}
}
K_THREAD_DEFINE(hands_tid, 1536, hands_thread, NULL, NULL, NULL, 7, 0, 0);

/* Hands service: 3c0a1f10-6d2e-4b8a-9c1d-5e7f8a9b0c1d, characteristic ...1f11...
 * Write uint16: where the hands point now, in minutes past 12:00 (0..719).
 * Read 4 bytes: the position and the target, each uint16 in steps (0xFFFF = unknown). */
#define HANDS_SVC_UUID BT_UUID_128_ENCODE(0x3c0a1f10, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
#define HANDS_CHR_UUID BT_UUID_128_ENCODE(0x3c0a1f11, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
static const struct bt_uuid_128 hands_svc_uuid = BT_UUID_INIT_128(HANDS_SVC_UUID);
static const struct bt_uuid_128 hands_chr_uuid = BT_UUID_INIT_128(HANDS_CHR_UUID);

static ssize_t hands_write(struct bt_conn *conn, const struct bt_gatt_attr *attr, const void *buf,
			   uint16_t len, uint16_t offset, uint8_t flags)
{
	if (offset != 0 || len != 2) {
		return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
	}
	uint16_t min = sys_get_le16(buf);

	if (min >= 720) {
		return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
	}
	pos_set(min * STEPS_PER_MIN);
	printk("hands: told they point at %u:%02u\n", min / 60 ? min / 60 : 12, min % 60);
	return len;
}

static ssize_t hands_read(struct bt_conn *conn, const struct bt_gatt_attr *attr, void *buf,
			  uint16_t len, uint16_t offset)
{
	uint8_t v[4];

	sys_put_le16((uint16_t)pos_get(), v);
	sys_put_le16((uint16_t)target_get(), v + 2);
	return bt_gatt_attr_read(conn, attr, buf, len, offset, v, sizeof(v));
}

BT_GATT_SERVICE_DEFINE(hands_svc,
	BT_GATT_PRIMARY_SERVICE(&hands_svc_uuid),
	BT_GATT_CHARACTERISTIC(&hands_chr_uuid.uuid, BT_GATT_CHRC_READ | BT_GATT_CHRC_WRITE,
			       BT_GATT_PERM_READ | BT_GATT_PERM_WRITE, hands_read, hands_write, NULL),
);
