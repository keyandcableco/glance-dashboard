#pragma once
#include <stdint.h>

int display_init(void);                    /* set up the LED bus and blank everything */
int display_blank(void);
void display_set_columns(const uint8_t cols[32]);   /* column 0 = left, bit 0 = top row */
void display_scan_start(void);
void display_scan_stop(void);
void display_probe_start(void);            /* watch the SWD mailbox, send what it holds */
void *display_probe_mailbox(void);
