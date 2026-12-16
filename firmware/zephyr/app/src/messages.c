/*
 * Messages on the face, for the bridge (glanced) or glance_message.py: up to 4 at a time, each a
 * line of text (printable ASCII, up to 120 characters) with a colour and a sound. A new one wakes
 * the face, plays its sound and scrolls across the matrix; the inner ring breathes in the oldest
 * one's colour while any is unread, and each scrolls by again in turn every few seconds (face.c). A
 * press of the side button answers the one on show (or the oldest), and the bridge can read which
 * was answered and when, so a question like "Meds taken?" is answered by a press. With none
 * unread, the inner ring can glow a steady status colour.
 *
 * Messages service 3c0a1f60-..., characteristic ...1f61...: write
 *   {1, id, r, g, b, sound, text...}  add (or replace the one with that id); sound: stock's sound
 *                                      n, 0xFE a beep, 0xFF none. Full: the oldest goes.
 *   {2, id}                            take message id off (0: all)
 *   {3, r, g, b}                       the status glow (0, 0, 0: none)
 *   {4, on}                            the face off (0) or on (1)
 *   {5, level}                         the rings' brightness, 0..128 (more is taken as 128);
 *                                      255: follow the light sensor again (as at boot)
 * Read 10 bytes: the number unread, their ids (4, oldest first, 0 = none), the last answered id
 * (0 = none yet), the seconds since it was answered (uint32, 0xFFFFFFFF = never).
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/bluetooth/gatt.h>
#include <zephyr/bluetooth/uuid.h>
#include <string.h>
#include "face.h"
#include "font5x8.h"
#include "messages.h"
#include "shows.h"
#include "sound.h"

static struct k_spinlock lock;
static struct message q[MSG_MAX];            /* oldest first; under lock */
static int n_msgs;
static uint32_t generation;                  /* bumped by every add */
static uint8_t glow[3];
static uint8_t last_answered;
static int64_t answered_at;                  /* uptime ms */

static void beep_fn(struct k_work *w)
{
	ARG_UNUSED(w);
	beep(150);
}
static K_WORK_DEFINE(beep_work, beep_fn);          /* not in the Bluetooth thread: beep blocks */

const uint8_t *glyph_cols(char c)
{
	return font5x8[(uint8_t)(c >= 32 && c < 127 ? c : '?') - 32];
}

unsigned int glyph_width(char c)
{
	if (c == ' ') {
		return 2;
	}
	const uint8_t *g = glyph_cols(c);
	unsigned int w = 5;

	while (w > 1 && g[w - 1] == 0) {
		w--;
	}
	return w;
}

int messages_count(uint32_t *gen)
{
	k_spinlock_key_t key = k_spin_lock(&lock);
	int n = n_msgs;

	if (gen) {
		*gen = generation;
	}
	k_spin_unlock(&lock, key);
	return n;
}

bool messages_get(int i, struct message *m)
{
	k_spinlock_key_t key = k_spin_lock(&lock);
	bool ok = i >= 0 && i < n_msgs;

	if (ok) {
		*m = q[i];
	}
	k_spin_unlock(&lock, key);
	return ok;
}

void messages_glow(uint8_t rgb[3])
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	memcpy(rgb, glow, 3);
	k_spin_unlock(&lock, key);
}

/* Under lock. */
static void drop(int i)
{
	memmove(&q[i], &q[i + 1], (n_msgs - i - 1) * sizeof(q[0]));
	n_msgs--;
}

static int find(uint8_t id)
{
	for (int i = 0; i < n_msgs; i++) {
		if (q[i].id == id) {
			return i;
		}
	}
	return -1;
}

bool messages_answer(int i)
{
	k_spinlock_key_t key = k_spin_lock(&lock);
	bool ok = i >= 0 && i < n_msgs;

	if (ok) {
		last_answered = q[i].id;
		answered_at = k_uptime_get();
		drop(i);
	}
	k_spin_unlock(&lock, key);
	if (ok) {
		printk("message %u answered\n", last_answered);
	}
	return ok;
}

static void add(uint8_t id, const uint8_t rgb[3], const uint8_t *text, unsigned int len)
{
	struct message m = { .id = id, .r = rgb[0], .g = rgb[1], .b = rgb[2] };

	for (unsigned int i = 0; i < len && m.len < MSG_LEN; i++) {
		uint8_t c = text[i];

		m.text[m.len++] = c >= 32 && c < 127 ? c : '?';
	}
	for (unsigned int i = 0; i < m.len; i++) {
		m.width += glyph_width(m.text[i]) + 1;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);
	int at = find(id);

	if (at >= 0) {
		drop(at);
	}
	if (n_msgs == MSG_MAX) {
		drop(0);
	}
	q[n_msgs++] = m;
	generation++;
	k_spin_unlock(&lock, key);
}

#define MSG_SVC_UUID BT_UUID_128_ENCODE(0x3c0a1f60, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
#define MSG_CHR_UUID BT_UUID_128_ENCODE(0x3c0a1f61, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
static const struct bt_uuid_128 msg_svc_uuid = BT_UUID_INIT_128(MSG_SVC_UUID);
static const struct bt_uuid_128 msg_chr_uuid = BT_UUID_INIT_128(MSG_CHR_UUID);

static ssize_t msg_write(struct bt_conn *conn, const struct bt_gatt_attr *attr, const void *buf,
			 uint16_t len, uint16_t offset, uint8_t flags)
{
	const uint8_t *p = buf;

	if (offset != 0 || len < 1) {
		return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
	}
	if (p[0] == 1) {
		if (len < 7 || p[1] == 0) {             /* some text, and an id */
			return BT_GATT_ERR(len < 7 ? BT_ATT_ERR_INVALID_ATTRIBUTE_LEN :
					   BT_ATT_ERR_VALUE_NOT_ALLOWED);
		}
		add(p[1], p + 2, p + 6, len - 6);
		printk("message %u: %.*s\n", p[1], (int)MIN(len - 6, MSG_LEN), (const char *)p + 6);
		face_wake();
		if (p[5] == 0xFE) {
			k_work_submit(&beep_work);
		} else if (p[5] != 0xFF) {
			sound_play(p[5]);
		}
	} else if (p[0] == 2 && len == 2) {
		k_spinlock_key_t key = k_spin_lock(&lock);

		if (p[1] == 0) {
			n_msgs = 0;
		} else if (find(p[1]) >= 0) {
			drop(find(p[1]));
		}
		k_spin_unlock(&lock, key);
	} else if (p[0] == 3 && len == 4) {
		k_spinlock_key_t key = k_spin_lock(&lock);

		memcpy(glow, p + 1, 3);
		k_spin_unlock(&lock, key);
		face_wake();
	} else if (p[0] == 4 && len == 2 && p[1] <= 1) {
		face_control(p[1], -1);
	} else if (p[0] == 5 && len == 2) {
		face_control(-1, p[1]);
	} else if (p[0] == 6 && len >= 2 && len <= 4 && (p[1] <= SHOW_COUNT || p[1] == 0xFF)) {
		/* {6, show, seconds (u16 LE, optional)}: show 1..8, 0 = each in turn, 0xFF = stop */
		shows_play(p[1] == 0xFF ? -1 : p[1], len == 4 ? sys_get_le16(p + 2) : len == 3 ? p[2] : 0);
	} else if (p[0] == 7 && len >= 5) {
		/* {7, passes, r, g, b, text...}: words round the rings; no text stops them */
		shows_text(p + 5, len - 5, p + 2, p[1]);
	} else {
		return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
	}
	return len;
}

static ssize_t msg_read(struct bt_conn *conn, const struct bt_gatt_attr *attr, void *buf,
			uint16_t len, uint16_t offset)
{
	uint8_t v[10] = {0};
	k_spinlock_key_t key = k_spin_lock(&lock);

	v[0] = n_msgs;
	for (int i = 0; i < n_msgs; i++) {
		v[1 + i] = q[i].id;
	}
	v[5] = last_answered;
	uint32_t ago = last_answered ? (uint32_t)((k_uptime_get() - answered_at) / 1000) : UINT32_MAX;

	k_spin_unlock(&lock, key);
	sys_put_le32(ago, v + 6);
	return bt_gatt_attr_read(conn, attr, buf, len, offset, v, sizeof(v));
}

BT_GATT_SERVICE_DEFINE(msg_svc,
	BT_GATT_PRIMARY_SERVICE(&msg_svc_uuid),
	BT_GATT_CHARACTERISTIC(&msg_chr_uuid.uuid, BT_GATT_CHRC_READ | BT_GATT_CHRC_WRITE,
			       BT_GATT_PERM_READ | BT_GATT_PERM_WRITE, msg_read, msg_write, NULL),
);
