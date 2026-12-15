/*
 * The LED bus, first steps: blank everything, then scan a test pattern on the 32x8 text matrix.
 *
 * From stock 1.6.7's display code (TIMER2 interrupt at 0x208b8, SPIM0 end handler at 0x209cc):
 * - SPIM0 (SCK P0.20, MOSI P0.18, 8 MHz, mode 0), latched by LTH (P0.19), feeds the three DM164
 *   LED drivers and the matrix's 5-byte line frame. INFERRED, not proven: whether the line frame
 *   sits in series in front of the DM164s (stock also sends a lone 5-byte frame, which would shift
 *   the DM164 chain if so) or is gated separately (P0.15 / CS_CMD?). Harmless for this test: GCK is
 *   stopped and EN_B is high, so the DM164 outputs stay dark whatever they latch.
 *   Stock sends per line: [MSEL P0.23 high] 72 bytes D&G + 5-byte line frame, [MSEL low] 144 bytes
 *   of grayscale, then the 5-byte line frame again; or just the 5-byte line frame when only the
 *   matrix changes. A timer sets LTH at the end of the line; the next line's interrupt clears it.
 * - Line frame (mapped by hand with the probe mailbox and the camera, 2026-12-15): the 32x8 matrix
 *   is four 8-column groups scanned by column. Byte 4 picks the column inside every group, active
 *   low: bit 7 = the group's leftmost column, bit 0 = its rightmost (0xFF = none). Bytes 3, 2, 1, 0
 *   are the rows of that column in groups 0..3, left to right; bit 0 = top row. 8 steps, about
 *   4 ms each in stock. The same select probably scans the rings (8 x 24 RGB). The bottom two rows
 *   have no LED in column 0.
 * Not driven here yet: GCK (P0.22), so the DM164 outputs (rings) stay dark; EN_B (P0.24) is held
 * high (rings off) by the board's pins_init.c.
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <nrfx.h>
#include <string.h>
#include "display.h"

#define PIN_SCK  20
#define PIN_MOSI 18
#define PIN_LTH  19
#define PIN_MSEL 23
#define PIN_GCK  22

#define CHAIN_BYTES (144 + 5)     /* DM164 grayscale x3, then the line frame */
#define LINE_OFF 0xFF             /* no line selected */

static uint8_t tx[CHAIN_BYTES] __aligned(4);      /* blank frame, thread context */
static uint8_t line_tx[5] __aligned(4);            /* scan frame, timer (ISR) context */
static uint8_t columns[32];      /* column 0 = leftmost; bit 0 = top row */
static uint8_t line;

/* Send n bytes from p on SPIM0 and wait (5 bytes take 5 us, 149 bytes 150 us). On a timeout the
 * SPIM is stopped and nothing should be latched. */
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
	k_busy_wait(5);
	NRF_P0->OUTCLR = 1u << PIN_LTH;
}

static void put_line_frame(uint8_t *p, uint32_t cols, uint8_t sel)
{
	p[0] = cols >> 24;
	p[1] = cols >> 16;
	p[2] = cols >> 8;
	p[3] = cols;
	p[4] = sel;
}

/* Every DM164 grayscale value 0 and no line selected, latched: everything dark. */
int display_blank(void)
{
	memset(tx, 0, sizeof(tx));
	put_line_frame(&tx[144], 0, LINE_OFF);
	int err = spim0_send(tx, CHAIN_BYTES, 2000);

	if (err == 0) {
		latch();
	}
	return err;
}

/* One step of the matrix scan: column `line` of each 8-column group, latched. */
static void scan_step(struct k_timer *t)
{
	ARG_UNUSED(t);
	line = (line + 1) & 7;
	uint32_t rows = columns[line] | columns[8 + line] << 8 | columns[16 + line] << 16 |
			(uint32_t)columns[24 + line] << 24;   /* byte 3 = group 0 ... byte 0 = group 3 */

	put_line_frame(line_tx, rows, (uint8_t)~(0x80u >> line));
	if (spim0_send(line_tx, 5, 50) == 0) {     /* 5 bytes take 5 us; never stall the ISR */
		latch();
	}
}
K_TIMER_DEFINE(scan_timer, scan_step, NULL);

void display_set_columns(const uint8_t cols[32])
{
	memcpy(columns, cols, sizeof(columns));
}

int display_init(void)
{
	NRF_P0->OUTCLR = (1u << PIN_SCK) | (1u << PIN_MOSI) | (1u << PIN_LTH) | (1u << PIN_MSEL) |
			 (1u << PIN_GCK);
	NRF_P0->PIN_CNF[PIN_SCK] = 1;      /* output, input buffer connected (SPIM's SCK) */
	NRF_P0->PIN_CNF[PIN_MOSI] = 3;
	NRF_P0->PIN_CNF[PIN_LTH] = 3;
	NRF_P0->PIN_CNF[PIN_MSEL] = 3;     /* low: grayscale mode */
	NRF_P0->PIN_CNF[PIN_GCK] = 3;      /* low: no PWM clock yet, DM164 outputs stay off */
	NRF_SPIM0->PSEL.SCK = PIN_SCK;
	NRF_SPIM0->PSEL.MOSI = PIN_MOSI;
	NRF_SPIM0->PSEL.MISO = 0xFFFFFFFFu;
	NRF_SPIM0->FREQUENCY = SPIM_FREQUENCY_FREQUENCY_M8;
	NRF_SPIM0->CONFIG = 0;            /* MSB first, mode 0 */
	NRF_SPIM0->ORC = 0;
	NRF_SPIM0->ENABLE = SPIM_ENABLE_ENABLE_Enabled;
	return display_blank();
}

/* Scan the matrix: 8 column steps, 2 ms each (62.5 Hz), like stock's ~4 ms but a little faster. */
void display_scan_start(void)
{
	k_timer_start(&scan_timer, K_MSEC(2), K_MSEC(2));
}

void display_scan_stop(void)
{
	k_timer_stop(&scan_timer);
	for (int i = 0; i < 3 && display_blank() != 0; i++) {
	}
}

/*
 * Probe mailbox, for working out the frame format by hand: over SWD, write data[0..len-1], flags
 * and magic, then bump seq. Every 50 ms the app sees the new seq, stops any scan, sets MSEL
 * (P0.23) from flags bit 0, sends the bytes on SPIM0, pulses LTH if flags bit 1, puts MSEL back
 * low, and writes ack = seq and err. Flags bit 2: scan data[0..31] as the 32 columns instead.
 * A raw frame is blanked again after 3 s, so a latched column never stays on at full duty.
 */
#define PROBE_MAGIC 0x4C454450u          /* "PDEL" */
#define PROBE_MSEL  BIT(0)
#define PROBE_LATCH BIT(1)
#define PROBE_SCAN  BIT(2)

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

	if (raw_since && k_uptime_get() - raw_since > 3000) {
		raw_since = 0;
		display_scan_stop();
		printk("probe: raw frame blanked\n");
	}

	if (*(volatile uint32_t *)&probe.magic == PROBE_MAGIC && seq != probe.ack) {
		uint32_t len = MIN(probe.len, sizeof(probe_tx));
		uint32_t flags = probe.flags;

		k_timer_stop(&scan_timer);
		raw_since = 0;
		memset(probe_tx, 0, sizeof(probe_tx));
		memcpy(probe_tx, probe.data, len);
		if (flags & PROBE_SCAN) {
			display_set_columns(probe_tx);
			display_scan_start();
			probe.err = 0;
		} else {
			if (flags & PROBE_MSEL) {
				NRF_P0->OUTSET = 1u << PIN_MSEL;
			}
			probe.err = len ? spim0_send(probe_tx, len, 2000) : 0;
			if (probe.err == 0 && (flags & PROBE_LATCH)) {
				latch();
				raw_since = k_uptime_get();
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
