#pragma once
#include <stdbool.h>
#include <stdint.h>

#define MSG_MAX 4
#define MSG_LEN 120

struct message {
	uint8_t id, r, g, b;
	uint8_t len;
	uint16_t width;          /* in matrix columns, spacing included */
	char text[MSG_LEN];
};

int messages_count(uint32_t *generation);     /* unread; generation changes with every add */
bool messages_get(int i, struct message *m);  /* 0 = oldest */
bool messages_answer(int i);                  /* the button answered message i */
void messages_glow(uint8_t rgb[3]);           /* the status glow, 0 0 0 = none */
unsigned int glyph_width(char c);             /* in the 5x8 font, without the spacing */
const uint8_t *glyph_cols(char c);            /* its 5 columns, bit 0 = top row */
