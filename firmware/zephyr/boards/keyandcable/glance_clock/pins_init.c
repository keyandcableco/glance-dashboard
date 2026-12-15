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
 */
#include <zephyr/init.h>
#include <nrfx.h>

#define PIN_CNF_OUTPUT 3u                     /* output, input buffer disconnected, standard drive */
#define PIN_CNF_OUTPUT_OPEN_DRAIN (3u | (6u << 8))   /* ... drive S0D1: low driven, high released */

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
	return 0;
}
SYS_INIT(glance_pins_init, EARLY, 0);
