/*
 * Resting state for pins stock never leaves floating, set at the earliest init in every image
 * for this board (MCUboot too). Why (2026-12-15): on battery, the clock lost power and RAM twice
 * about 9.5 s into an MCUboot swap (about 10 s with these pins floating); the app, which sets them
 * within a fraction of a second, runs for hours. With this file, updates then worked on USB and,
 * again, on battery alone (0.1.6, same day; the battery had charged on USB in between, so a
 * stronger battery may have helped too). Stock at rest, and our app: P0.15 high,
 * P0.13 high (PWM1's idle level, inverted pin), P0.10 low (speaker amp off), P0.09 low (speaker).
 * Display off until we drive it (poked live with Greg watching, 2026-12-15): P0.24 high keeps the
 * ring blocks off (low lights them), P0.26 high keeps the hour numbers off (their dimmer, active low).
 *
 * The LED bus is blanked here too: whatever the matrix registers last latched (a line with its
 * columns on) would otherwise stay lit at full duty through a reset and an MCUboot swap.
 * 149 bytes on SPIM0 (SCK P0.20, MOSI P0.18) clear the three DM164 grayscale frames and the
 * 5-byte line frame whatever the chain order, ending with line select 0xFF (no line), and LTH
 * (P0.19) latches it.
 */
#include <zephyr/init.h>
#include <nrfx.h>

#define PIN_CNF_OUTPUT 3u                     /* output, input buffer disconnected, standard drive */
#define PIN_CNF_OUTPUT_OPEN_DRAIN (3u | (6u << 8))   /* ... drive S0D1: low driven, high released */

#define PIN_MOSI 18
#define PIN_LTH  19
#define PIN_SCK  20
#define PIN_GCK  22
#define PIN_MSEL 23

static uint8_t blank_tx[144 + 5] __aligned(4);

static int spim0_send_blocking(const uint8_t *p, uint32_t n)
{
	NRF_SPIM0->TXD.PTR = (uint32_t)p;
	NRF_SPIM0->TXD.MAXCNT = n;
	NRF_SPIM0->RXD.MAXCNT = 0;
	NRF_SPIM0->EVENTS_END = 0;
	NRF_SPIM0->TASKS_START = 1;
	for (int i = 0; i < 2000 && !NRF_SPIM0->EVENTS_END; i++) {
		NRFX_DELAY_US(1);
	}
	if (!NRF_SPIM0->EVENTS_END) {
		NRF_SPIM0->EVENTS_STOPPED = 0;
		NRF_SPIM0->TASKS_STOP = 1;
		for (int i = 0; i < 100 && !NRF_SPIM0->EVENTS_STOPPED; i++) {
			NRFX_DELAY_US(1);
		}
		return -1;
	}
	NRF_SPIM0->EVENTS_END = 0;
	return 0;
}

static void glance_led_bus_blank(void)
{
	NRF_P0->OUTCLR = (1u << PIN_SCK) | (1u << PIN_MOSI) | (1u << PIN_LTH) | (1u << PIN_GCK) |
			 (1u << PIN_MSEL);
	NRF_P0->PIN_CNF[PIN_SCK] = 1;      /* output, input buffer connected (SPIM's SCK) */
	NRF_P0->PIN_CNF[PIN_MOSI] = PIN_CNF_OUTPUT;
	NRF_P0->PIN_CNF[PIN_LTH] = PIN_CNF_OUTPUT;
	NRF_P0->PIN_CNF[PIN_GCK] = PIN_CNF_OUTPUT;   /* low: no PWM clock, DM164 outputs stay off */
	NRF_P0->PIN_CNF[PIN_MSEL] = PIN_CNF_OUTPUT;  /* low: grayscale mode */
	NRF_SPIM0->PSEL.SCK = PIN_SCK;
	NRF_SPIM0->PSEL.MOSI = PIN_MOSI;
	NRF_SPIM0->PSEL.MISO = 0xFFFFFFFFu;
	NRF_SPIM0->FREQUENCY = SPIM_FREQUENCY_FREQUENCY_M8;
	NRF_SPIM0->CONFIG = 0;
	NRF_SPIM0->ORC = 0;
	NRF_SPIM0->ENABLE = SPIM_ENABLE_ENABLE_Enabled;

	for (int i = 0; i < (int)sizeof(blank_tx); i++) {
		blank_tx[i] = 0;
	}
	blank_tx[sizeof(blank_tx) - 1] = 0xFF;      /* line select: none */
	if (spim0_send_blocking(blank_tx, sizeof(blank_tx)) == 0) {
		NRF_P0->OUTSET = 1u << PIN_LTH;
		NRFX_DELAY_US(5);
		NRF_P0->OUTCLR = 1u << PIN_LTH;
	}
	NRF_SPIM0->ENABLE = 0;
}

static int glance_pins_init(void)
{
	NRF_P0->OUTSET = (1u << 15) | (1u << 13) | (1u << 24) | (1u << 26);
	NRF_P0->OUTCLR = (1u << 10) | (1u << 9);
	NRF_P0->PIN_CNF[15] = PIN_CNF_OUTPUT;
	NRF_P0->PIN_CNF[13] = PIN_CNF_OUTPUT;
	NRF_P0->PIN_CNF[10] = PIN_CNF_OUTPUT;
	NRF_P0->PIN_CNF[9] = PIN_CNF_OUTPUT;
	NRF_P0->PIN_CNF[24] = PIN_CNF_OUTPUT_OPEN_DRAIN;   /* as stock: the board pulls it up */
	NRF_P0->PIN_CNF[26] = PIN_CNF_OUTPUT;
	glance_led_bus_blank();
	return 0;
}
SYS_INIT(glance_pins_init, EARLY, 0);
