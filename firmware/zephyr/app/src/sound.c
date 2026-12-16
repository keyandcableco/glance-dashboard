/*
 * Sound, as stock plays it (hand-checked 2026-12-15): PWM0 on P0.09 is the audio, 16 MHz with a
 * top of 64 (a 250 kHz carrier), P0.10 high enables the amp, and P0.15 high plus PWM1 on P0.13
 * (top 1023, value 0x178) must be on too.
 *
 * Stock's 17 sounds are on the external flash: a directory at 0xA0000 (a count, then each WAV's
 * offset from 0xA0000), each a 25 kHz, 16-bit mono WAV. Sound n plays by streaming its samples
 * into PWM0: 512-sample buffers, played alternately (seq 0, seq 1, looping), each held for 10
 * carrier periods (REFRESH 9), so 250 kHz / 10 = 25 kHz. The thread refills a buffer once it's
 * played (polled every 2 ms; a buffer lasts 20 ms).
 *
 * Over Bluetooth (service 3c0a1f20-..., characteristic ...1f21...): write 1 byte n to play sound n;
 * {1, n} sets the hourly chime to sound n (0xFF = none), {2, v} the volume (0..255). Read 3 bytes:
 * the number of sounds, the chime, the volume. The chime plays on the hour, 8:00 to 21:00 only. Both
 * settings are kept in retained RAM. No pairing, as the rest: fine on the bench.
 *
 * PWM1 also dims the hour-number LEDs: its channel 1 is P0.26 (active low), stock's dimmer.
 */
#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/flash.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/bluetooth/bluetooth.h>
#include <zephyr/bluetooth/gatt.h>
#include <zephyr/bluetooth/uuid.h>
#include <nrfx.h>
#include "face.h"
#include "retained.h"
#include "sound.h"

#define PIN_SPEAKER 9
#define PIN_PWM1 13
#define PIN_NUMBERS 26
#define TOP 64
#define AMPLITUDE 16
#define HOLD 62

#define DIR_ADDR 0xA0000u
#define MAX_SOUNDS 32
#define BUF_SAMPLES 512
#define SOUND_MAGIC 0x50D5u
#define DEFAULT_VOLUME 128
#define NO_CHIME 0xFF
#define CHIME_FIRST_HOUR 8
#define CHIME_LAST_HOUR 21

static const struct gpio_dt_spec amp_en = GPIO_DT_SPEC_GET(DT_NODELABEL(amp_enable), gpios);
static const struct gpio_dt_spec snd_on = GPIO_DT_SPEC_GET(DT_NODELABEL(sound_on), gpios);
static const struct device *const xf = DEVICE_DT_GET(DT_NODELABEL(ext_flash));
static uint16_t tone[2] __aligned(4) = { TOP / 2 + AMPLITUDE, TOP / 2 - AMPLITUDE };
static uint16_t pwm1_values[4] __aligned(4) = { 0x0178, 0, 0, 0 };   /* ch0 P0.13, ch1 P0.26 */
static int16_t bufs[2][BUF_SAMPLES] __aligned(4);
static K_MUTEX_DEFINE(sound_lock);
K_MSGQ_DEFINE(play_q, sizeof(uint8_t), 4, 1);
static uint8_t n_sounds;
static bool ready;

/* --- settings -------------------------------------------------------------------------------- */
static uint8_t chime = NO_CHIME, volume = DEFAULT_VOLUME;

static void settings_load(void)
{
	uint32_t v = RETAINED->sound;

	if ((v >> 16) == SOUND_MAGIC && RETAINED->sound_check == ~v) {
		chime = (v >> 8) & 0xFF;
		volume = v & 0xFF;
	}
}

static void settings_save(void)
{
	uint32_t v = ((uint32_t)SOUND_MAGIC << 16) | ((uint32_t)chime << 8) | volume;

	RETAINED->sound = v;
	RETAINED->sound_check = ~v;
}

/* --- PWM1: P0.13 for sound, P0.26 for the hour numbers ------------------------------------------ */
static void pwm1_load(void)
{
	NRF_PWM1->TASKS_SEQSTART[0] = 1;   /* plays the 4 values once; the outputs keep them */
}

void numbers_set(unsigned int per_mille)
{
	if (per_mille > 1000) {
		per_mille = 1000;
	}
	/* Polarity bit clear: the pin is low (lit) for value/1023 of each period. */
	pwm1_values[1] = (uint16_t)(per_mille * 1023u / 1000u);
	pwm1_load();
}

int sound_init(void)
{
	if (!gpio_is_ready_dt(&amp_en) || !gpio_is_ready_dt(&snd_on)) {
		return -ENODEV;
	}
	gpio_pin_configure_dt(&amp_en, GPIO_OUTPUT_INACTIVE);
	gpio_pin_configure_dt(&snd_on, GPIO_OUTPUT_ACTIVE);

	/* PWM1, inverted idle level on P0.13 as stock leaves it after a sound; P0.26 idles high
	 * (numbers off, pins_init.c). */
	NRF_P0->OUTSET = (1u << PIN_PWM1) | (1u << PIN_NUMBERS);
	NRF_P0->PIN_CNF[PIN_PWM1] = 3;
	NRF_P0->PIN_CNF[PIN_NUMBERS] = 3;
	NRF_PWM1->PSEL.OUT[0] = PIN_PWM1;
	NRF_PWM1->PSEL.OUT[1] = PIN_NUMBERS;
	NRF_PWM1->ENABLE = 1;
	NRF_PWM1->MODE = 0;
	NRF_PWM1->PRESCALER = 0;
	NRF_PWM1->COUNTERTOP = 1023;
	NRF_PWM1->DECODER = PWM_DECODER_LOAD_Individual << PWM_DECODER_LOAD_Pos;
	NRF_PWM1->SEQ[0].PTR = (uint32_t)pwm1_values;
	NRF_PWM1->SEQ[0].CNT = ARRAY_SIZE(pwm1_values);
	NRF_PWM1->SEQ[0].REFRESH = 0;
	NRF_PWM1->SEQ[0].ENDDELAY = 0;
	NRF_PWM1->LOOP = 0;
	NRF_PWM1->SHORTS = 0;
	pwm1_load();

	NRF_P0->OUTCLR = 1u << PIN_SPEAKER;
	NRF_P0->PIN_CNF[PIN_SPEAKER] = 3;
	settings_load();
	ready = true;
	return 0;
}

static void amp_on(void)
{
	gpio_pin_set_dt(&amp_en, 1);
	k_msleep(5);
	NRF_PWM0->PSEL.OUT[0] = PIN_SPEAKER;
	NRF_PWM0->ENABLE = 1;
	NRF_PWM0->MODE = 0;
	NRF_PWM0->PRESCALER = 0;
	NRF_PWM0->COUNTERTOP = TOP;
	NRF_PWM0->DECODER = 0;
}

static void amp_off(void)
{
	NRF_PWM0->SHORTS = 0;           /* first, so a LOOPSDONE can't restart sequence 0 */
	NRF_PWM0->TASKS_STOP = 1;
	int64_t end = k_uptime_get() + 10;

	while (!NRF_PWM0->EVENTS_STOPPED && k_uptime_get() < end) {
		k_yield();
	}
	NRF_PWM0->ENABLE = 0;
	NRF_PWM0->PSEL.OUT[0] = 0xFFFFFFFFu;
	NRF_P0->OUTCLR = 1u << PIN_SPEAKER;
	gpio_pin_set_dt(&amp_en, 0);
}

/* About 2 kHz for `ms` milliseconds (each PWM loop is two tone periods, about 1 ms). Dropped while
 * a sound plays, so the button's work item never waits (the face runs on the same work queue). */
void beep(uint32_t ms)
{
	if (!ready || k_mutex_lock(&sound_lock, K_NO_WAIT)) {
		return;
	}
	amp_on();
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
	amp_off();
	k_mutex_unlock(&sound_lock);
}

/* --- the sounds on the external flash ------------------------------------------------------------ */
static uint32_t dir[MAX_SOUNDS];

static int dir_read(void)
{
	uint32_t head[1 + MAX_SOUNDS];

	if (!device_is_ready(xf) || flash_read(xf, DIR_ADDR, head, sizeof(head))) {
		return -EIO;
	}
	uint32_t n = sys_le32_to_cpu(head[0]);

	if (n == 0 || n > MAX_SOUNDS) {
		return -ENOENT;
	}
	for (uint32_t i = 0; i < n; i++) {
		dir[i] = DIR_ADDR + sys_le32_to_cpu(head[1 + i]);
	}
	n_sounds = n;
	return 0;
}

/* Finds sound n's samples: checks it's a 25 kHz, 16-bit mono PCM WAV. */
static int wav_find(unsigned int n, uint32_t *data, uint32_t *len)
{
	uint8_t h[12];
	uint32_t at = dir[n], end;

	if (flash_read(xf, at, h, 12) || memcmp(h, "RIFF", 4) || memcmp(h + 8, "WAVE", 4)) {
		return -EINVAL;
	}
	end = at + 8 + sys_get_le32(h + 4);
	at += 12;
	bool fmt_ok = false;

	while (at + 8 <= end) {
		uint8_t c[24];

		if (flash_read(xf, at, c, 8)) {
			return -EIO;
		}
		uint32_t size = sys_get_le32(c + 4);

		if (size > end - at - 8) {
			return -EINVAL;             /* a chunk past the end: not a sound */
		}

		if (!memcmp(c, "fmt ", 4) && size >= 16) {
			if (flash_read(xf, at + 8, c + 8, 16)) {
				return -EIO;
			}
			fmt_ok = sys_get_le16(c + 8) == 1 && sys_get_le16(c + 10) == 1 &&
				 sys_get_le32(c + 12) == 25000 && sys_get_le16(c + 22) == 16;
		} else if (!memcmp(c, "data", 4)) {
			if (!fmt_ok) {
				return -ENOTSUP;
			}
			*data = at + 8;
			*len = MIN(size, end - (at + 8)) / 2;
			return 0;
		}
		at += 8 + size + (size & 1);
	}
	return -ENOENT;
}

/* Reads the next samples of the sound into buffer b as PWM values; pads with silence at the end.
 * Returns how many samples were real. */
static uint32_t fill(int b, uint32_t *at, uint32_t *left)
{
	uint32_t n = MIN(*left, (uint32_t)BUF_SAMPLES);
	int16_t *s = bufs[b];

	if (n && flash_read(xf, *at, s, n * 2)) {
		printk("sound: flash read failed, stopping\n");
		n = 0;
		*left = 0;
	}
	for (uint32_t i = 0; i < BUF_SAMPLES; i++) {
		int32_t v = TOP / 2;

		if (i < n) {
			/* sample (+-32768) x volume (0..255) -> +-32 */
			v += ((int32_t)sys_le16_to_cpu(s[i]) * volume) >> 18;
		}
		((uint16_t *)s)[i] = (uint16_t)CLAMP(v, 0, TOP);
	}
	*at += n * 2;
	*left -= n;
	return n;
}

static int play(unsigned int n)
{
	uint32_t at, left;
	int err;

	if (n >= n_sounds) {
		return -EINVAL;
	}
	err = wav_find(n, &at, &left);
	if (err) {
		printk("sound %u: not a WAV we can play (%d)\n", n, err);
		return err;
	}
	printk("sound %u: %u samples at 0x%x\n", n, left, at);
	k_mutex_lock(&sound_lock, K_FOREVER);
	fill(0, &at, &left);
	fill(1, &at, &left);
	amp_on();
	for (int i = 0; i < 2; i++) {
		NRF_PWM0->SEQ[i].PTR = (uint32_t)bufs[i];
		NRF_PWM0->SEQ[i].CNT = BUF_SAMPLES;
		NRF_PWM0->SEQ[i].REFRESH = 9;
		NRF_PWM0->SEQ[i].ENDDELAY = 0;
		NRF_PWM0->EVENTS_SEQEND[i] = 0;
	}
	NRF_PWM0->LOOP = 1;
	NRF_PWM0->SHORTS = PWM_SHORTS_LOOPSDONE_SEQSTART0_Msk;
	NRF_PWM0->EVENTS_STOPPED = 0;
	NRF_PWM0->TASKS_SEQSTART[0] = 1;

	/* Refill each buffer once it's played; stop after the first buffer of only silence. */
	int quiet = 0, late = 0;
	int64_t end = k_uptime_get() + 60000;

	while (quiet < 2 && k_uptime_get() < end) {
		if (NRF_PWM0->EVENTS_SEQEND[0] && NRF_PWM0->EVENTS_SEQEND[1]) {
			late++;                     /* both played before a refill: a stutter */
		}
		for (int i = 0; i < 2; i++) {
			if (NRF_PWM0->EVENTS_SEQEND[i]) {
				NRF_PWM0->EVENTS_SEQEND[i] = 0;
				if (quiet || fill(i, &at, &left) == 0) {
					quiet++;
				}
			}
		}
		k_msleep(2);
	}
	amp_off();
	k_mutex_unlock(&sound_lock);
	if (late) {
		printk("sound %u: %d late refills\n", n, late);
	}
	return 0;
}

void sound_play(unsigned int n)
{
	uint8_t v = n;

	k_msgq_put(&play_q, &v, K_NO_WAIT);
}

/* --- the player and the hourly chime ----------------------------------------------------------- */
static void sound_thread(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	int err = dir_read();
	int last_hour = -1;                 /* the hour last chimed, or the hour the time was found in */

	printk("sounds: %u on the external flash (%d), chime %d, volume %u\n", n_sounds, err,
	       chime == NO_CHIME ? -1 : chime, volume);
	for (;;) {
		uint8_t n;

		if (k_msgq_get(&play_q, &n, K_MSEC(500)) == 0) {
			if (ready) {
				play(n);
			}
			continue;
		}
		uint32_t sod;

		if (!face_local_time(&sod)) {
			continue;
		}
		int hour = sod / 3600;

		/* Only an hour that turned while we watched chimes, so a reset or a time set doesn't;
		 * a sound playing at the turn delays the chime, up to a minute. */
		if (last_hour < 0) {
			last_hour = hour;
		} else if (hour != last_hour) {
			last_hour = hour;
			if (chime != NO_CHIME && sod % 3600 < 60 && hour >= CHIME_FIRST_HOUR &&
			    hour <= CHIME_LAST_HOUR && ready) {
				play(chime);
			}
		}
	}
}
K_THREAD_DEFINE(sound_tid, 1536, sound_thread, NULL, NULL, NULL, 8, 0, 500);

/* --- Bluetooth ----------------------------------------------------------------------------------- */
#define SOUND_SVC_UUID BT_UUID_128_ENCODE(0x3c0a1f20, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
#define SOUND_CHR_UUID BT_UUID_128_ENCODE(0x3c0a1f21, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
static const struct bt_uuid_128 sound_svc_uuid = BT_UUID_INIT_128(SOUND_SVC_UUID);
static const struct bt_uuid_128 sound_chr_uuid = BT_UUID_INIT_128(SOUND_CHR_UUID);

static ssize_t sound_write(struct bt_conn *conn, const struct bt_gatt_attr *attr, const void *buf,
			   uint16_t len, uint16_t offset, uint8_t flags)
{
	const uint8_t *p = buf;

	if (offset != 0 || len < 1 || len > 2) {
		return BT_GATT_ERR(BT_ATT_ERR_INVALID_ATTRIBUTE_LEN);
	}
	if (len == 1) {
		if (p[0] >= n_sounds) {
			return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
		}
		sound_play(p[0]);
	} else if (p[0] == 1) {
		if (p[1] != NO_CHIME && p[1] >= n_sounds) {
			return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
		}
		chime = p[1];
		settings_save();
	} else if (p[0] == 2) {
		volume = p[1];
		settings_save();
	} else {
		return BT_GATT_ERR(BT_ATT_ERR_VALUE_NOT_ALLOWED);
	}
	return len;
}

static ssize_t sound_read(struct bt_conn *conn, const struct bt_gatt_attr *attr, void *buf,
			  uint16_t len, uint16_t offset)
{
	uint8_t v[3] = { n_sounds, chime, volume };

	return bt_gatt_attr_read(conn, attr, buf, len, offset, v, sizeof(v));
}

BT_GATT_SERVICE_DEFINE(sound_svc,
	BT_GATT_PRIMARY_SERVICE(&sound_svc_uuid),
	BT_GATT_CHARACTERISTIC(&sound_chr_uuid.uuid, BT_GATT_CHRC_READ | BT_GATT_CHRC_WRITE,
			       BT_GATT_PERM_READ | BT_GATT_PERM_WRITE, sound_read, sound_write, NULL),
);
