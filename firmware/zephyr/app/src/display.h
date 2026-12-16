#pragma once
#include <stdbool.h>
#include <stdint.h>

int display_init(void);                    /* set up the LED bus and blank everything */
int display_blank(void);
void display_set_columns(const uint8_t cols[32]);   /* column 0 = left, bit 0 = top row */
/* ring 0 = outer ... 3 = inner; pos 0..47 clockwise from 12 o'clock */
void display_set_ring(unsigned int ring, unsigned int pos, uint8_t r, uint8_t g, uint8_t b);
void display_clear(void);                  /* matrix and rings off (in the buffers) */
int display_scan_start(void);              /* scan matrix and rings */
void display_scan_stop(void);              /* stop and blank */
bool display_scanning(void);
int display_set_brightness(uint8_t gb);    /* rings: (gb + 1) / 256 of full current */
void display_probe_start(void);            /* watch the SWD mailbox, send what it holds */
void *display_probe_mailbox(void);
