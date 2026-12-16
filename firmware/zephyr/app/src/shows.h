#pragma once
#include <stdbool.h>
#include <stdint.h>

/* Light shows on the four rings, and words scrolling round them (shows.c). */
#define SHOW_COUNT 8

/* From any thread (the Bluetooth RX thread): */
void shows_play(int n, unsigned int seconds);  /* show 1..SHOW_COUNT for seconds (0 = 15); 0 = each in turn; -1 = stop */
void shows_text(const uint8_t *text, unsigned int len, const uint8_t rgb[3], unsigned int passes);  /* 0 passes = until stopped */
void shows_stop(void);                         /* the show and the words */

/* From the face's tick (the system work queue): */
bool shows_draw(int64_t up, uint8_t rings[4][48][3], const char **label);  /* a show in place of the rings */
bool shows_draw_text(int64_t up, uint8_t rings[4][48][3]);                 /* the words over the top half */
