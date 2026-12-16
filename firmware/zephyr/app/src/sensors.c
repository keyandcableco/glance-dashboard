/*
 * What the board can sense, read every 2 s: the four analog inputs stock samples (SAADC), and the
 * digital inputs stock sets up beside them. From stock's code (1.6.7, 0x23dd4): P0.27 is driven
 * low as the ADC starts (likely a sensor or divider's low side), P0.11 and P0.12 are inputs with
 * pull-ups (the charger's power-good and charging lines, low = active), P0.29 an input. Stock
 * samples VDD-AIN1 (P0.03), VDD/2, AIN0 (P0.02) and AIN2 (P0.04). Here each is read plainly
 * (single-ended, gain 1/6: 0..3.6 V) and shown over Bluetooth (glance_sensors.py). AIN2 is the
 * light sensor (found
 * 2026-12-15: about 117 mV under a lamp, 34 mV with the front covered); its average over about
 * 15 s sets the brightness (face.c). Unplugging the family clock (2026-12-15) showed P0.11 is power
 * good (low while USB power is in), P0.12 charging (low while it charges) and AIN0 the charge
 * current (about 460 mV as a charge starts, falling as it tops off; 0 when full or unplugged).
 * AIN1 is likely the battery through a divider (3010 mV charging, 2973 on battery); not scaled yet.
 *
 * Sensors service 3c0a1f40-..., characteristic ...1f41..., read 11 bytes: AIN0, AIN1, AIN2 and VDD
 * in mV (uint16 each, little endian), the inputs (bit 0 = P0.11, 1 = P0.12, 2 = P0.29, 3 = the
 * side button P0.25; 1 = high), and a uint16 count of reads.
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/bluetooth/gatt.h>
#include <zephyr/bluetooth/uuid.h>
#include <nrfx.h>
#include "sensors.h"

#define PIN_SENSE_LOW 27
#define PIN_CHG_A 11
#define PIN_CHG_B 12
#define PIN_IN29 29
#define PIN_BUTTON 25

#define N_CH 4
static const uint8_t ch_pin[N_CH] = { 1, 2, 3, 9 };   /* PSELP: AIN0, AIN1, AIN2, VDD */
static volatile int16_t adc_buf[N_CH];                 /* EasyDMA writes it */

static struct k_spinlock lock;
static struct sensors now;
static int32_t light_x16 = -1;                         /* AIN2's average, mV x 16; -1 = none */

static bool wait_event(volatile uint32_t *ev, int us)
{
	for (int i = 0; i < us; i++) {
		if (*ev) {
			return true;
		}
		k_busy_wait(1);
	}
	return false;
}

static bool adc_read(uint16_t mv[N_CH], bool calibrate)
{
	NRF_SAADC->ENABLE = 1;
	if (calibrate) {
		NRF_SAADC->EVENTS_CALIBRATEDONE = 0;
		NRF_SAADC->TASKS_CALIBRATEOFFSET = 1;
		wait_event(&NRF_SAADC->EVENTS_CALIBRATEDONE, 5000);
	}
	NRF_SAADC->RESOLUTION = 2;                  /* 12 bit */
	NRF_SAADC->OVERSAMPLE = 0;
	for (int c = 0; c < 8; c++) {
		NRF_SAADC->CH[c].PSELP = c < N_CH ? ch_pin[c] : 0;
		NRF_SAADC->CH[c].PSELN = 0;
		NRF_SAADC->CH[c].CONFIG = 5u << 16;     /* gain 1/6, internal 0.6 V, 40 us, single */
	}
	NRF_SAADC->RESULT.PTR = (uint32_t)adc_buf;
	NRF_SAADC->RESULT.MAXCNT = N_CH;
	NRF_SAADC->EVENTS_STARTED = 0;
	NRF_SAADC->EVENTS_END = 0;
	NRF_SAADC->EVENTS_STOPPED = 0;
	NRF_SAADC->TASKS_START = 1;
	bool ok = wait_event(&NRF_SAADC->EVENTS_STARTED, 2000);

	if (ok) {
		NRF_SAADC->TASKS_SAMPLE = 1;            /* scan mode: one task samples every channel */
		ok = wait_event(&NRF_SAADC->EVENTS_END, 2000);
	}
	NRF_SAADC->TASKS_STOP = 1;
	wait_event(&NRF_SAADC->EVENTS_STOPPED, 2000);
	NRF_SAADC->ENABLE = 0;
	for (int c = 0; c < N_CH; c++) {
		int32_t v = adc_buf[c];

		mv[c] = v <= 0 ? 0 : (uint16_t)(v * 3600 / 4096);
	}
	return ok;
}

static uint8_t inputs(void)
{
	uint32_t in = NRF_P0->IN;

	return ((in >> PIN_CHG_A) & 1) | ((in >> PIN_CHG_B) & 1) << 1 | ((in >> PIN_IN29) & 1) << 2 |
	       ((in >> PIN_BUTTON) & 1) << 3;
}

void sensors_get(struct sensors *s)
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	*s = now;
	k_spin_unlock(&lock, key);
}

int sensors_light_mv(void)
{
	k_spinlock_key_t key = k_spin_lock(&lock);
	int32_t v = light_x16;

	k_spin_unlock(&lock, key);
	return v < 0 ? -1 : (v + 8) / 16;
}

bool sensors_plugged(void)
{
	struct sensors s;

	sensors_get(&s);
	/* PG (P0.11) or CHG (P0.12) low: USB power is in (checked by unplugging, 2026-12-15) */
	return s.reads && (s.inputs & 3) != 3;
}

static void sensors_thread(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	NRF_P0->OUTCLR = 1u << PIN_SENSE_LOW;
	NRF_P0->PIN_CNF[PIN_SENSE_LOW] = 3;          /* output, low, as stock */
	NRF_P0->PIN_CNF[PIN_CHG_A] = 3u << 2;        /* input, pull-up */
	NRF_P0->PIN_CNF[PIN_CHG_B] = 3u << 2;
	NRF_P0->PIN_CNF[PIN_IN29] = 0;               /* input, no pull */
	k_msleep(5);
	for (uint32_t n = 0;; n++) {
		uint16_t mv[N_CH];
		bool ok = adc_read(mv, n % 300 == 0);     /* calibrate now and every 10 minutes */
		uint8_t in = inputs();
		k_spinlock_key_t key = k_spin_lock(&lock);

		if (ok) {
			now.ain0_mv = mv[0];
			now.ain1_mv = mv[1];
			now.ain2_mv = mv[2];
			now.vdd_mv = mv[3];
			/* 2 s reads, 1/8 each: about 15 s to follow a change */
			light_x16 = light_x16 < 0 ? mv[2] * 16 : light_x16 + (mv[2] * 16 - light_x16) / 8;
		}
		now.inputs = in;
		now.reads++;
		k_spin_unlock(&lock, key);
		if (n % 30 == 0) {
			printk("sensors: AIN0 %u AIN1 %u AIN2 %u VDD %u mV, inputs 0x%x%s\n", mv[0],
			       mv[1], mv[2], mv[3], in, ok ? "" : " (ADC timed out)");
		}
		k_msleep(2000);
	}
}
K_THREAD_DEFINE(sensors_tid, 1024, sensors_thread, NULL, NULL, NULL, 9, 0, 1500);

#define SENS_SVC_UUID BT_UUID_128_ENCODE(0x3c0a1f40, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
#define SENS_CHR_UUID BT_UUID_128_ENCODE(0x3c0a1f41, 0x6d2e, 0x4b8a, 0x9c1d, 0x5e7f8a9b0c1d)
static const struct bt_uuid_128 sens_svc_uuid = BT_UUID_INIT_128(SENS_SVC_UUID);
static const struct bt_uuid_128 sens_chr_uuid = BT_UUID_INIT_128(SENS_CHR_UUID);

static ssize_t sens_read(struct bt_conn *conn, const struct bt_gatt_attr *attr, void *buf,
			 uint16_t len, uint16_t offset)
{
	struct sensors s;
	uint8_t v[11];

	sensors_get(&s);
	sys_put_le16(s.ain0_mv, v);
	sys_put_le16(s.ain1_mv, v + 2);
	sys_put_le16(s.ain2_mv, v + 4);
	sys_put_le16(s.vdd_mv, v + 6);
	v[8] = s.inputs;
	sys_put_le16((uint16_t)s.reads, v + 9);
	return bt_gatt_attr_read(conn, attr, buf, len, offset, v, sizeof(v));
}

BT_GATT_SERVICE_DEFINE(sens_svc,
	BT_GATT_PRIMARY_SERVICE(&sens_svc_uuid),
	BT_GATT_CHARACTERISTIC(&sens_chr_uuid.uuid, BT_GATT_CHRC_READ, BT_GATT_PERM_READ,
			       sens_read, NULL, NULL),
);
