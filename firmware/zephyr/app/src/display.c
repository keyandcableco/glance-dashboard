/*
 * The LED display: the 32x8 white text matrix and the four 48-LED RGB rings, on one bus.
 *
 * Mapped on the family clock on 2026-12-15, by sending frames through the probe mailbox below
 * and watching the phone camera. Stock 1.6.7's display code is at 0x208b8 (TIMER2 interrupt) and
 * 0x209cc (SPIM0 end).
 * - SPIM0: SCK P0.20, MOSI P0.18, 8 MHz, mode 0. LTH (P0.19) latches everything. The chain is
 *   three DM164 LED drivers, then 5 bytes of matrix and line-select registers nearest the MCU.
 *   A 144 + 5-byte send fills it all.
 * - The 5-byte frame: byte 4 is the line select, one bit low. Line b drives ring line b and
 *   matrix column 7 - b inside each 8-column group. Bytes 3, 2, 1, 0 are that column's rows in
 *   matrix groups 0..3, left to right; bit 0 = top row. Rows 6 and 7 have no LED in column 0.
 * - The rings: ring R (0 = outer, 3 = inner) is lines 2R and 2R + 1. Positions 0..47 run
 *   clockwise from 12 o'clock. Chip c (c = 0 is sent first) covers positions (2 - c) * 16 .. +15:
 *   the first 8 on the odd line, the next 8 on the even line, LED k = outputs 3k (red), 3k + 1
 *   (green), 3k + 2 (blue). Each chip takes 48 bytes of grayscale: 16 bits per output, IOUT23
 *   first, MSB first. MSEL (P0.23) high selects the 24-byte dot-correction and global-brightness
 *   frame instead.
 * - GCK (P0.22) is the DM164 PWM clock: 4 MHz from PWM2, as in stock. LTH restarts the PWM. EN_B
 *   (P0.24) high blanks the DM164 outputs, and the board's pins_init.c holds it high until we scan.
 *
 * The scan runs 8 lines x 2 ms. Each tick latches the frame sent during the last tick, then
 * starts the DMA for the next one, so the timer interrupt never waits on the SPIM.
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <nrfx.h>
#include <string.h>
#include "display.h"

#define PIN_SCK  20
#define PIN_MOSI 18
#define PIN_LTH  19
#define PIN_GCK  22
#define PIN_MSEL 23
#define PIN_EN_B 24

#define GD_BYTES    144           /* 3 chips x 24 outputs x 16 bits */
#define CHAIN_BYTES (GD_BYTES + 5)
#define LINE_OFF    0xFF          /* no line selected */
#define GRAY_MAX    7800          /* PWM counts in one 2 ms line at 4 MHz, with margin */

static uint8_t tx[CHAIN_BYTES] __aligned(4);          /* thread context: blank, D&G, probe */
static uint8_t frame[2][CHAIN_BYTES] __aligned(4);    /* scan, timer (ISR) context */
static uint8_t columns[32];      /* column 0 = leftmost; bit 0 = top row */
static uint8_t ring_rgb[4][48][3];
static uint16_t gamma_lut[256];
static uint8_t global_brightness = 0x80;   /* DM164 GB, same for R, G, B: (GB + 1) / 256 of Imax */
static uint8_t step, buf;
static volatile bool dma_pending;
static bool scanning;

/* Send n bytes from p on SPIM0 and wait (149 bytes take 150 us). On a timeout the SPIM is
 * stopped and nothing should be latched. */
static int spim0_send(const uint8_t *p, uint32_t n, int timeout_us)
{
	NRF_SPIM0->TXD.PTR = (uint32_t)p;
	NRF_SPIM0->TXD.MAXCNT = n;
	NRF_SPIM0->RXD.MAXCNT = 0;
	NRF_SPIM0->EVENTS_END = 0;
	NRF_SPIM0->TASKS_START = 1;
	for (int i = 0; i < timeout_us && !NRF_SPIM0->EVENTS_END; i++) {
		k_busy_wait(1);
	}
	if (!NRF_SPIM0->EVENTS_END) {
		NRF_SPIM0->EVENTS_STOPPED = 0;
		NRF_SPIM0->TASKS_STOP = 1;
		for (int i = 0; i < 100 && !NRF_SPIM0->EVENTS_STOPPED; i++) {
			k_busy_wait(1);
		}
		return -ETIMEDOUT;
	}
	NRF_SPIM0->EVENTS_END = 0;
	return 0;
}

static void latch(void)
{
	NRF_P0->OUTSET = 1u << PIN_LTH;
	k_busy_wait(2);
	NRF_P0->OUTCLR = 1u << PIN_LTH;
}

static void put_line_frame(uint8_t *p, uint32_t rows, uint8_t sel)
{
	p[0] = rows >> 24;       /* group 3 */
	p[1] = rows >> 16;
	p[2] = rows >> 8;
	p[3] = rows;             /* group 0 */
	p[4] = sel;
}

/* GCK, the DM164s' PWM clock, from PWM2: 16 MHz / 4 = 4 MHz, 50 %, as stock's 4 MHz. The last
 * value of a finished sequence keeps playing until TASKS_STOP. */
static uint16_t gck_seq[1] = {2};

static void gck_run(bool on)
{
	if (on) {
		NRF_PWM2->PSEL.OUT[0] = PIN_GCK;
		NRF_PWM2->ENABLE = 1;
		NRF_PWM2->MODE = PWM_MODE_UPDOWN_Up;
		NRF_PWM2->PRESCALER = PWM_PRESCALER_PRESCALER_DIV_1;
		NRF_PWM2->COUNTERTOP = 4;
		NRF_PWM2->DECODER = 0;              /* common load, refresh count */
		NRF_PWM2->LOOP = 0;
		NRF_PWM2->SEQ[0].PTR = (uint32_t)gck_seq;
		NRF_PWM2->SEQ[0].CNT = 1;
		NRF_PWM2->SEQ[0].REFRESH = 0;
		NRF_PWM2->SEQ[0].ENDDELAY = 0;
		NRF_PWM2->TASKS_SEQSTART[0] = 1;
	} else if (NRF_PWM2->ENABLE) {
		NRF_PWM2->TASKS_STOP = 1;
		k_busy_wait(10);
		NRF_PWM2->ENABLE = 0;
		NRF_PWM2->PSEL.OUT[0] = 0xFFFFFFFFu;   /* back to the GPIO: P0.22 low */
	}
}

static void outputs_enable(bool on)
{
	if (on) {
		NRF_P0->OUTCLR = 1u << PIN_EN_B;
	} else {
		NRF_P0->OUTSET = 1u << PIN_EN_B;
	}
}

/* Every DM164 grayscale value 0 and no line selected, latched: everything dark. */
int display_blank(void)
{
	memset(tx, 0, sizeof(tx));
	put_line_frame(&tx[GD_BYTES], 0, LINE_OFF);
	int err = spim0_send(tx, CHAIN_BYTES, 2000);

	if (err == 0) {
		latch();
	}
	return err;
}

/* Dot correction 0x7F on every output and the global brightness, with no line selected. */
static int send_dot_and_global(void)
{
	for (int c = 0; c < 3; c++) {
		memset(&tx[c * 24], 0xFF, 21);                 /* 24 x 7-bit DC, all 0x7F */
		memset(&tx[c * 24 + 21], global_brightness, 3); /* GB red, green, blue */
	}
	put_line_frame(&tx[72], 0, LINE_OFF);
	NRF_P0->OUTSET = 1u << PIN_MSEL;
	int err = spim0_send(tx, 72 + 5, 2000);

	if (err == 0) {
		latch();
	}
	NRF_P0->OUTCLR = 1u << PIN_MSEL;
	return err;
}

/* The frame for line b: the rings' grayscale for that line, then the matrix column 7 - b. */
static void compose(uint8_t *f, unsigned int b)
{
	unsigned int ring = b >> 1;
	unsigned int first = (b & 1) ? 0 : 8;          /* odd line: first 8 of each 16 */

	for (unsigned int c = 0; c < 3; c++) {
		uint8_t *chip = &f[c * 48];
		unsigned int base = (2 - c) * 16 + first;

		for (unsigned int k = 0; k < 8; k++) {
			const uint8_t *rgb = ring_rgb[ring][base + k];

			for (unsigned int j = 0; j < 3; j++) {
				uint16_t v = gamma_lut[rgb[j]];
				unsigned int iout = 3 * k + j;

				chip[(23 - iout) * 2] = v >> 8;
				chip[(23 - iout) * 2 + 1] = v;
			}
		}
	}
	unsigned int col = 7 - b;
	uint32_t rows = columns[col] | columns[8 + col] << 8 | columns[16 + col] << 16 |
			(uint32_t)columns[24 + col] << 24;

	put_line_frame(&f[GD_BYTES], rows, (uint8_t)~(1u << b));
}

static void scan_step(struct k_timer *t)
{
	ARG_UNUSED(t);
	if (dma_pending) {
		dma_pending = false;
		if (NRF_SPIM0->EVENTS_END) {               /* sent in full: show it */
			NRF_SPIM0->EVENTS_END = 0;
			latch();
		} else {           /* stuck: drop it, rings off, try again next tick */
			NRF_SPIM0->TASKS_STOP = 1;
			outputs_enable(false);
			return;
		}
		outputs_enable(true);
	}
	step = (step + 1) & 7;
	buf ^= 1;
	compose(frame[buf], step);
	NRF_SPIM0->TXD.PTR = (uint32_t)frame[buf];
	NRF_SPIM0->TXD.MAXCNT = CHAIN_BYTES;
	NRF_SPIM0->RXD.MAXCNT = 0;
	NRF_SPIM0->EVENTS_END = 0;
	NRF_SPIM0->TASKS_START = 1;
	dma_pending = true;
}
K_TIMER_DEFINE(scan_timer, scan_step, NULL);

/* Stop the timer and let a transfer in flight finish (no ISR can run after k_timer_stop). */
static void scan_halt(void)
{
	k_timer_stop(&scan_timer);
	for (int i = 0; i < 300 && dma_pending && !NRF_SPIM0->EVENTS_END; i++) {
		k_busy_wait(1);
	}
	if (dma_pending && !NRF_SPIM0->EVENTS_END) {
		NRF_SPIM0->EVENTS_STOPPED = 0;
		NRF_SPIM0->TASKS_STOP = 1;
		for (int i = 0; i < 100 && !NRF_SPIM0->EVENTS_STOPPED; i++) {
			k_busy_wait(1);
		}
	}
	dma_pending = false;
	NRF_SPIM0->EVENTS_END = 0;
}

bool display_scanning(void)
{
	return scanning;
}

void display_set_columns(const uint8_t cols[32])
{
	memcpy(columns, cols, sizeof(columns));
}

void display_set_ring(unsigned int ring, unsigned int pos, uint8_t r, uint8_t g, uint8_t b)
{
	if (ring < 4 && pos < 48) {
		ring_rgb[ring][pos][0] = r;
		ring_rgb[ring][pos][1] = g;
		ring_rgb[ring][pos][2] = b;
	}
}

void display_clear(void)
{
	memset(columns, 0, sizeof(columns));
	memset(ring_rgb, 0, sizeof(ring_rgb));
}

int display_init(void)
{
	for (int v = 0; v < 256; v++) {
		gamma_lut[v] = (uint32_t)v * v * GRAY_MAX / (255 * 255);
	}
	NRF_P0->OUTCLR = (1u << PIN_SCK) | (1u << PIN_MOSI) | (1u << PIN_LTH) | (1u << PIN_MSEL) |
			 (1u << PIN_GCK);
	NRF_P0->PIN_CNF[PIN_SCK] = 1;      /* output, input buffer connected (SPIM's SCK) */
	NRF_P0->PIN_CNF[PIN_MOSI] = 3;
	NRF_P0->PIN_CNF[PIN_LTH] = 3;
	NRF_P0->PIN_CNF[PIN_MSEL] = 3;     /* low: grayscale mode */
	NRF_P0->PIN_CNF[PIN_GCK] = 3;      /* low until the scan runs */
	NRF_SPIM0->PSEL.SCK = PIN_SCK;
	NRF_SPIM0->PSEL.MOSI = PIN_MOSI;
	NRF_SPIM0->PSEL.MISO = 0xFFFFFFFFu;
	NRF_SPIM0->FREQUENCY = SPIM_FREQUENCY_FREQUENCY_M8;
	NRF_SPIM0->CONFIG = 0;            /* MSB first, mode 0 */
	NRF_SPIM0->ORC = 0;
	NRF_SPIM0->ENABLE = SPIM_ENABLE_ENABLE_Enabled;
	return display_blank();
}

/* Scan matrix and rings: 8 lines, 2 ms each (62.5 Hz); stock uses about 4 ms per line. */
int display_scan_start(void)
{
	scan_halt();
	int err = send_dot_and_global();

	if (err) {
		return err;
	}
	gck_run(true);
	outputs_enable(true);
	scanning = true;
	k_timer_start(&scan_timer, K_MSEC(2), K_MSEC(2));
	return 0;
}

/* The DM164s' global brightness: sent at once if scanning (a frame goes dark), else at the next
 * start. Call from one thread, like the start and stop. */
int display_set_brightness(uint8_t gb)
{
	global_brightness = gb;
	if (!scanning) {
		return 0;
	}
	int err = display_scan_start();

	if (err) {
		display_scan_stop();            /* the scan timer is stopped: don't leave a line lit */
	}
	return err;
}

void display_scan_stop(void)
{
	scan_halt();
	outputs_enable(false);
	gck_run(false);
	scanning = false;
	for (int i = 0; i < 3 && display_blank() != 0; i++) {
	}
}

/*
 * Probe mailbox, for working out the frame format by hand: over SWD, write data[0..len-1], flags
 * and magic, then bump seq. Every 50 ms the app sees the new seq, stops any scan, sets MSEL
 * (P0.23) from flags bit 0, sends the bytes on SPIM0, pulses LTH if flags bit 1, puts MSEL back
 * low, and writes ack = seq and err. Flags bit 2: scan data[0..31] as the 32 columns instead
 * (rings as they are). Flags bit 3: run GCK; bit 4: EN_B low (DM164 outputs enabled), for raw
 * frames. A raw frame is blanked again after 6 s (GCK stopped, EN_B high), so a latched line
 * never stays on at full duty.
 */
#define PROBE_MAGIC 0x4C454450u          /* "PDEL" */
#define PROBE_MSEL  BIT(0)
#define PROBE_LATCH BIT(1)
#define PROBE_SCAN  BIT(2)
#define PROBE_GCK   BIT(3)
#define PROBE_ENB   BIT(4)

static struct {
	uint32_t magic;
	uint32_t seq;
	uint32_t ack;
	int32_t err;
	uint32_t len;
	uint32_t flags;
	uint8_t data[160];
} __aligned(4) probe;

static uint8_t probe_tx[160] __aligned(4);

static void probe_poll(struct k_work *w)
{
	struct k_work_delayable *dw = k_work_delayable_from_work(w);
	static int64_t raw_since;
	uint32_t seq = *(volatile uint32_t *)&probe.seq;

	if (raw_since && k_uptime_get() - raw_since > 6000) {
		raw_since = 0;
		display_scan_stop();
		printk("probe: raw frame blanked\n");
	}

	if (*(volatile uint32_t *)&probe.magic == PROBE_MAGIC && seq != probe.ack) {
		uint32_t len = MIN(probe.len, sizeof(probe_tx));
		uint32_t flags = probe.flags;

		raw_since = 0;
		memset(probe_tx, 0, sizeof(probe_tx));
		memcpy(probe_tx, probe.data, len);
		if (flags & PROBE_SCAN) {
			display_set_columns(probe_tx);
			probe.err = display_scan_start();
		} else {
			scan_halt();
			scanning = false;
			gck_run(flags & PROBE_GCK);
			outputs_enable(flags & PROBE_ENB);
			if (flags & PROBE_MSEL) {
				NRF_P0->OUTSET = 1u << PIN_MSEL;
			}
			probe.err = len ? spim0_send(probe_tx, len, 2000) : 0;
			if (probe.err == 0 && (flags & PROBE_LATCH)) {
				latch();
			}
			if ((flags & (PROBE_LATCH | PROBE_GCK | PROBE_ENB)) != 0) {
				raw_since = k_uptime_get();     /* blank again in 6 s */
			}
			NRF_P0->OUTCLR = 1u << PIN_MSEL;
		}
		probe.ack = seq;
		printk("probe %u: %u bytes, flags %x, err %d\n", seq, len, flags, probe.err);
	}
	k_work_reschedule(dw, K_MSEC(50));
}
static K_WORK_DELAYABLE_DEFINE(probe_work, probe_poll);

void *display_probe_mailbox(void)
{
	return &probe;
}

void display_probe_start(void)
{
	k_work_reschedule(&probe_work, K_MSEC(50));
}

/* A fatal error: DM164 outputs off, then reset, so the boot's early blank clears the bus.
 * Without this, Zephyr would halt with the last line latched and lit at full duty. */
#include <zephyr/fatal.h>

void k_sys_fatal_error_handler(unsigned int reason, const struct arch_esf *esf)
{
	ARG_UNUSED(esf);
	NRF_P0->OUTSET = 1u << PIN_EN_B;
	printk("fatal error %u: display off, resetting\n", reason);
	NVIC_SystemReset();
	CODE_UNREACHABLE;
}
