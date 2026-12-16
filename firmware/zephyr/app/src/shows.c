/*
 * Light shows on the rings, and words round them: what stock could only replay as its own canned
 * animations, drawn here LED by LED, 20 times a second, so things move, fade and pile up.
 *
 *   1 Rainbow   a rainbow spiral turning one way while a bright band turns the other
 *   2 Fire      flames: heat sparks on the outer ring and rises inward, cooling as it goes
 *   3 Rain      drops fall from 12 down both sides, speeding up, and splash at 6
 *   4 Snow      flakes drift down, wander between rings, and pile up at 6
 *   5 Party     confetti: random colours (some pastel) that light and fade
 *   6 Aurora    slow green-to-violet curtains
 *   7 Comets    a comet with a fading tail on each ring, each its own speed and way round
 *   8 Ripple    waves of light from the centre out, a new colour each wave
 *
 * Words: the 3x4 ring font (ringfont.h, the bridge's ringwords font), the outer ring the top of each
 * letter, scrolling right to left across the top half, from 3 o'clock to 9, soft at both ends, any
 * length; the matrix keeps the time.
 *
 * Over Bluetooth through the messages characteristic (messages.c): {6, n, seconds} plays show n
 * (0 = each in turn, 8 s apiece, its name on the matrix; 0xFF = stop); {7, passes, r, g, b, text...}
 * scrolls the words (0 passes = until stopped).
 */
#include <zephyr/kernel.h>
#include <zephyr/sys/util.h>
#include <stdlib.h>
#include <string.h>

#include "shows.h"
#include "ringfont.h"
#include "face.h"

#define FULL (48 * 256)                 /* once round a ring, in 1/256 of an LED */
#define DEFAULT_S 15
#define MAX_S 3600
#define DEMO_EACH_MS 8000
#define TEXT_LEN 64
#define TEXT_COL_MS 110                 /* the words move a column this often */
#define WINDOW 25                       /* columns across the top half: 9 o'clock to 3 */

static const char *const names[SHOW_COUNT] = {
	"Rainbow", "Fire", "Rain", "Snow", "Party", "Aurora", "Comets", "Ripple",
};

/* What Bluetooth asked for, under the lock; the tick copies it. */
static struct k_spinlock lock;
static struct {
	int show;                        /* 0 none, 1..SHOW_COUNT, -1 each in turn */
	unsigned int seconds;
	uint32_t gen;
	char text[TEXT_LEN];
	uint8_t text_len, rgb[3];
	unsigned int passes;
	uint32_t text_gen;
} req;

/* The tick's own state. */
static int show;
static int64_t show_t0, show_end;
static uint32_t show_gen;
static int last_drawn = -1;             /* the show whose state was set up */
static char text[TEXT_LEN];
static uint8_t text_len, text_rgb[3];
static unsigned int text_passes;
static int64_t text_t0;
static uint32_t text_gen;
static bool text_on;

void shows_play(int n, unsigned int seconds)
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	req.show = n < 0 ? 0 : n == 0 ? -1 : MIN(n, SHOW_COUNT);
	req.seconds = seconds ? MIN(seconds, MAX_S) : DEFAULT_S;
	req.gen++;
	k_spin_unlock(&lock, key);
	if (n >= 0) {
		face_wake();
	}
}

void shows_text(const uint8_t *t, unsigned int len, const uint8_t rgb[3], unsigned int passes)
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	req.text_len = MIN(len, TEXT_LEN);
	memcpy(req.text, t, req.text_len);
	memcpy(req.rgb, rgb, 3);
	req.passes = passes;
	req.text_gen++;
	k_spin_unlock(&lock, key);
	face_wake();
}

void shows_stop(void)
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	req.show = 0;
	req.gen++;
	req.text_len = 0;
	req.text_gen++;
	k_spin_unlock(&lock, key);
}

/* --- drawing helpers --- */
static uint32_t rng = 2463534242u;

static uint32_t rnd(void)
{
	rng ^= rng << 13;
	rng ^= rng >> 17;
	rng ^= rng << 5;
	return rng;
}

static int rnd_in(int lo, int hi)       /* lo..hi */
{
	return lo + (int)(rnd() % (uint32_t)(hi - lo + 1));
}

static const int8_t quarter[65] = {
	0, 3, 6, 9, 12, 16, 19, 22, 25, 28, 31, 34, 37, 40, 43, 46, 49, 51, 54, 57, 60, 63, 65,
	68, 71, 73, 76, 78, 81, 83, 85, 88, 90, 92, 94, 96, 98, 100, 102, 104, 106, 107, 109, 111,
	112, 113, 115, 116, 117, 118, 120, 121, 122, 122, 123, 124, 125, 125, 126, 126, 126, 127,
	127, 127, 127,
};

static int isin(int x)                  /* x: 256 a full turn; -127..127 */
{
	x &= 255;
	int q = x & 63;

	switch (x >> 6) {
	case 0: return quarter[q];
	case 1: return quarter[64 - q];
	case 2: return -quarter[q];
	default: return -quarter[64 - q];
	}
}

static int wrap(int64_t v, int64_t m)
{
	return (int)(((v % m) + m) % m);
}

static void add(uint8_t *c, uint8_t r, uint8_t g, uint8_t b, int k)   /* k: 0..256, the brighter wins */
{
	k = CLAMP(k, 0, 256);
	c[0] = MAX(c[0], r * k / 256);
	c[1] = MAX(c[1], g * k / 256);
	c[2] = MAX(c[2], b * k / 256);
}

/* A light at p (1/256 LED, may fall between two LEDs). */
static void put(uint8_t rings[4][48][3], unsigned int ring, int p, uint8_t r, uint8_t g, uint8_t b, int k)
{
	p = wrap(p, FULL);
	int i = p >> 8, f = p & 255;

	add(rings[ring][i], r, g, b, k * (256 - f) / 256);
	add(rings[ring][(i + 1) % 48], r, g, b, k * f / 256);
}

static void hue(int h, uint8_t *c)      /* h: 0..1535 round the colour wheel */
{
	h = wrap(h, 1536);
	int x = h % 256, sector = h / 256;
	uint8_t up = x, down = 255 - x;
	const uint8_t v[6][3] = { {255, up, 0}, {down, 255, 0}, {0, 255, up},
				  {0, down, 255}, {up, 0, 255}, {255, 0, down} };

	memcpy(c, v[sector], 3);
}

/* --- 1 Rainbow --- */
static void rainbow(int64_t t, uint8_t rings[4][48][3])
{
	for (unsigned int r = 0; r < 4; r++) {
		for (unsigned int i = 0; i < 48; i++) {
			uint8_t c[3];
			int band = isin((int)(i * 256 / 48) + (int)(t * 256 / 2600) + (int)r * 24);

			hue((int)(i * 1536 / 48) + (int)r * 256 - (int)(t * 1536 / 4000), c);
			add(rings[r][i], c[0], c[1], c[2], 150 + band * 106 / 127);
		}
	}
}

/* --- 2 Fire --- */
static uint8_t heat[4][48];

/* Black, dark red, red, orange, amber. No yellow or white: on this clock's LEDs (green the
   strongest, as with stock's colours) yellow shows green and white shows blue. */
static void heat_colour(int h, uint8_t *c)
{
	c[0] = h < 96 ? h * 255 / 96 : 255;
	c[1] = h < 96 ? 0 : (h - 96) * 130 / 159;
	c[2] = 0;
}

static void fire(uint8_t rings[4][48][3])
{
	static const uint8_t cool[4] = {40, 26, 32, 44};   /* tuned in a simulation: the outer ring
							      averages a third of full heat, flaring often */
	uint8_t next[4][48];

	for (unsigned int i = 0; i < 48; i++) {
		int h = heat[0][i] - rnd_in(0, cool[0]);

		if (rnd() % 100 < 15) {
			h += rnd_in(60, 160);
		}
		next[0][i] = CLAMP(h, 0, 255);
		for (unsigned int r = 1; r < 4; r++) {   /* rises inward from the ring outside it */
			const uint8_t *o = heat[r - 1];
			int up = (o[(i + 47) % 48] + 2 * o[i] + o[(i + 1) % 48] + 2 * heat[r][i]) / 6;

			next[r][i] = CLAMP(up - rnd_in(0, cool[r]), 0, 255);
		}
	}
	memcpy(heat, next, sizeof(heat));
	for (unsigned int r = 0; r < 4; r++) {
		for (unsigned int i = 0; i < 48; i++) {
			uint8_t c[3];

			heat_colour(heat[r][i], c);
			add(rings[r][i], c[0], c[1], c[2], 256);
		}
	}
}

/* --- 3 Rain and 4 Snow: things falling from 12 down either side to 6 --- */
#define DROPS 16
#define HALF (24 * 256)
static struct faller {
	uint8_t ring, left, splash, wait;
	int pos, speed;                     /* along its side from 12, in 1/256 LED */
} drops[DROPS];
static int pile[4];                     /* snow at 6 o'clock, LEDs up each side, in 1/256 */

static void respawn(struct faller *d, bool snow)
{
	d->ring = rnd_in(0, 3);
	d->left = rnd() & 1;
	d->pos = 0;
	d->speed = snow ? rnd_in(55, 95) : rnd_in(20, 60);
	d->splash = 0;
	d->wait = rnd_in(0, snow ? 30 : 14);
}

static int side_pos(const struct faller *d, int pos)
{
	return d->left ? FULL - pos : pos;
}

static void rain(uint8_t rings[4][48][3])
{
	for (unsigned int n = 0; n < DROPS; n++) {
		struct faller *d = &drops[n];

		if (d->wait) {
			d->wait--;
			continue;
		}
		if (d->splash) {                 /* a splash, out across the rings, fading */
			int k = d->splash * 256 / 5;

			for (int r = 0; r < 4; r++) {
				int dr = abs(r - d->ring);

				put(rings, r, HALF - 256 * (dr + 1), 120, 170, 255, k / (dr + 1));
				put(rings, r, HALF + 256 * (dr + 1), 120, 170, 255, k / (dr + 1));
			}
			if (--d->splash == 0) {
				respawn(d, false);
			}
			continue;
		}
		d->speed += 14;                  /* gravity */
		d->pos += d->speed;
		if (d->pos >= HALF) {
			d->pos = HALF;
			d->splash = 5;
		}
		for (int k = 0; k < 4 && d->pos - k * d->speed / 2 >= 0; k++) {   /* the drop and its streak */
			put(rings, d->ring, side_pos(d, d->pos - k * d->speed / 2), 70, 130, 255, 256 - k * 64);
		}
	}
}

static void snow(uint8_t rings[4][48][3])
{
	for (unsigned int r = 0; r < 4; r++) {   /* the pile, soft at its top */
		for (int up = 0; up * 256 < pile[r]; up++) {
			int k = MIN(256, pile[r] - up * 256);

			put(rings, r, HALF - up * 256, 170, 180, 220, k);
			put(rings, r, HALF + up * 256, 170, 180, 220, k);
		}
	}
	for (unsigned int n = 0; n < DROPS; n++) {
		struct faller *d = &drops[n];

		if (d->wait) {
			d->wait--;
			continue;
		}
		d->pos += d->speed;
		if (rnd() % 40 == 0) {           /* drifts to a neighbouring ring */
			d->ring = d->ring == 0 ? 1 : d->ring == 3 ? 2 : d->ring + (rnd() & 1 ? 1 : -1);
		}
		if (d->pos >= HALF - pile[d->ring]) {
			pile[d->ring] = MIN(pile[d->ring] + 96, 12 * 256);
			respawn(d, true);
			continue;
		}
		put(rings, d->ring, side_pos(d, d->pos), 255, 255, 255, 170 + (int)(rnd() % 87));
	}
}

/* --- 5 Party --- */
static uint8_t glow[4][48][3];

static void party(uint8_t rings[4][48][3])
{
	for (unsigned int r = 0; r < 4; r++) {
		for (unsigned int i = 0; i < 48; i++) {
			for (unsigned int c = 0; c < 3; c++) {
				glow[r][i][c] = glow[r][i][c] * 236 / 256;
			}
		}
	}
	for (int n = rnd_in(1, 3); n > 0; n--) {
		uint8_t *px = glow[rnd() % 4][rnd() % 48];

		hue(rnd_in(0, 1535), px);
		if (rnd() % 4 == 0) {            /* a pastel */
			for (unsigned int c = 0; c < 3; c++) {
				px[c] = (px[c] + 255) / 2;
			}
		}
	}
	for (unsigned int r = 0; r < 4; r++) {
		for (unsigned int i = 0; i < 48; i++) {
			add(rings[r][i], glow[r][i][0], glow[r][i][1], glow[r][i][2], 256);
		}
	}
}

/* --- 6 Aurora --- */
static void aurora(int64_t t, uint8_t rings[4][48][3])
{
	for (unsigned int r = 0; r < 4; r++) {
		for (unsigned int i = 0; i < 48; i++) {
			int x = (int)(i * 256 / 48);
			int a = isin(x * 3 + (int)(t / 14) + (int)r * 22);
			int b = isin(x * 2 - (int)(t / 23) + (int)r * 50);
			int k = (a + b) * 256 / 200;
			uint8_t c[3];

			hue(560 + (isin(x + (int)(t / 31) + (int)r * 40) + 127) * 560 / 254, c);
			add(rings[r][i], c[0], c[1], c[2], k);
		}
	}
}

/* --- 7 Comets --- */
static void comets(int64_t t, uint8_t rings[4][48][3])
{
	static const int period[4] = {1700, 2300, 2900, 3700};
	const int tail = 12 * 256;

	for (unsigned int r = 0; r < 4; r++) {
		int dir = r % 2 ? -1 : 1;
		int head = dir * (int)((t % period[r]) * FULL / period[r]) + (int)r * FULL / 4;
		uint8_t c[3];

		hue((int)r * 384 + (int)(t / 8), c);
		for (int d = 0; d < tail; d += 128) {    /* the tail, fading behind the head */
			int k = (tail - d) * 256 / tail;

			put(rings, r, head - dir * d, c[0], c[1], c[2], k * k / 256);
		}
		put(rings, r, head, 255, 255, 255, 230);
	}
}

/* --- 8 Ripple --- */
static void ripple(int64_t t, uint8_t rings[4][48][3])
{
	for (unsigned int r = 0; r < 4; r++) {
		int64_t tr = t - (int64_t)(3 - r) * 160;   /* the inner ring first */

		if (tr < 0) {
			continue;
		}
		int ph = (int)(tr % 1400), k = ph < 350 ? 256 - ph * 256 / 350 : 0;
		uint8_t c[3];

		hue((int)(tr / 1400) * 330, c);
		for (unsigned int i = 0; i < 48; i++) {
			int shimmer = 210 + isin((int)(i * 256 / 16) + (int)(t / 6)) * 46 / 127;

			add(rings[r][i], c[0], c[1], c[2], k * shimmer / 256);
		}
	}
}

static void setup(int n)
{
	rng ^= k_cycle_get_32();
	if (rng == 0) {                     /* xorshift would stay at 0 */
		rng = 2463534242u;
	}
	memset(heat, 0, sizeof(heat));
	memset(glow, 0, sizeof(glow));
	memset(pile, 0, sizeof(pile));
	for (unsigned int i = 0; i < DROPS; i++) {
		respawn(&drops[i], n == 4);
		drops[i].wait = rnd_in(0, n == 4 ? 60 : 30);   /* staggered starts */
	}
}

bool shows_draw(int64_t up, uint8_t rings[4][48][3], const char **label)
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	if (req.gen != show_gen) {
		show_gen = req.gen;
		show = req.show;
		show_t0 = up;
		show_end = show < 0 ? up + (int64_t)SHOW_COUNT * DEMO_EACH_MS : up + (int64_t)req.seconds * 1000;
		last_drawn = -1;
	}
	k_spin_unlock(&lock, key);

	*label = NULL;
	if (show == 0 || up >= show_end) {
		show = 0;
		return false;
	}
	int64_t t = up - show_t0;
	int n = show;

	if (show < 0) {
		n = 1 + (int)(t / DEMO_EACH_MS);
		t %= DEMO_EACH_MS;
		*label = names[n - 1];
	}
	if (n != last_drawn) {
		setup(n);
		last_drawn = n;
	}
	memset(rings, 0, 4 * 48 * 3);
	switch (n) {
	case 1: rainbow(t, rings); break;
	case 2: fire(rings); break;
	case 3: rain(rings); break;
	case 4: snow(rings); break;
	case 5: party(rings); break;
	case 6: aurora(t, rings); break;
	case 7: comets(t, rings); break;
	default: ripple(t, rings); break;
	}
	int64_t left = show < 0 ? DEMO_EACH_MS - t : show_end - up;
	int fade = (int)MIN(t, left);           /* each show in and out over 400 ms */

	if (fade < 400) {
		for (unsigned int r = 0; r < 4; r++) {
			for (unsigned int i = 0; i < 48; i++) {
				for (unsigned int c = 0; c < 3; c++) {
					rings[r][i][c] = rings[r][i][c] * fade / 400;
				}
			}
		}
	}
	return true;
}

/* --- words round the rings --- */
static const struct ring_glyph *glyph(char c)
{
	if (c == '~') {
		return &ring_heart;
	}
	if (c >= 'a' && c <= 'z') {
		c -= 32;
	}
	return c >= 32 && c < 96 && ring_font[c - 32].width ? &ring_font[c - 32] : &ring_font[0];
}

static int text_width(void)
{
	int w = 0;

	for (unsigned int i = 0; i < text_len; i++) {
		w += glyph(text[i])->width + 1;
	}
	return w;
}

/* Column x of the words (bit 0 = the outer ring), 0 past either end. */
static uint8_t text_col(int x)
{
	for (unsigned int i = 0; i < text_len && x >= 0; i++) {
		const struct ring_glyph *g = glyph(text[i]);

		if (x < g->width) {
			return g->cols[x];
		}
		x -= g->width + 1;
	}
	return 0;
}

bool shows_draw_text(int64_t up, uint8_t rings[4][48][3])
{
	k_spinlock_key_t key = k_spin_lock(&lock);

	if (req.text_gen != text_gen) {
		text_gen = req.text_gen;
		text_len = req.text_len;
		memcpy(text, req.text, text_len);
		memcpy(text_rgb, req.rgb, 3);
		text_passes = req.passes;
		text_t0 = up;
		text_on = text_len > 0;
	}
	k_spin_unlock(&lock, key);

	if (!text_on) {
		return false;
	}
	int lap = text_width() + WINDOW;         /* in from the right until gone off the left */
	int64_t step = (up - text_t0) / TEXT_COL_MS;

	if (text_passes && step >= (int64_t)lap * text_passes) {
		text_on = false;
		return false;
	}
	int s = (int)(step % lap);

	for (int w = 0; w < WINDOW; w++) {       /* w = 0 at 9 o'clock, clockwise to 3 */
		int p = (36 + w) % 48;
		uint8_t col = text_col(s - WINDOW + w);
		int edge = MIN(w, WINDOW - 1 - w), k = edge == 0 ? 90 : edge == 1 ? 170 : 256;
		int sheen = 200 + isin((w - (int)(up / 40)) * 12) * 56 / 127;   /* a light running through */

		for (unsigned int r = 0; r < 4; r++) {
			memset(rings[r][p], 0, 3);
			if (col & BIT(r)) {
				add(rings[r][p], text_rgb[0], text_rgb[1], text_rgb[2], k * sheen / 256);
			}
		}
	}
	return true;
}
