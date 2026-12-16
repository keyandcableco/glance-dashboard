#pragma once
/*
 * The top 256 bytes of RAM, kept out of every image by the board's devicetree (sram0 ends at
 * 0x2000FF00, in MCUboot and in the app), so what's here survives a reset and an update, though
 * not a power loss. Each part carries its own check, so a part that wasn't written reads as unset.
 * Add fields only at the end, so older layouts stay readable.
 */
#include <stdint.h>
#include <zephyr/sys/util.h>

#define RETAINED_ADDR 0x2000FF00u
#define RETAINED_SIZE 0x100u

struct retained {
	/* the hands (hands.c) */
	uint32_t hands_magic;
	uint32_t hands_pos;          /* steps from 12:00 */
	uint32_t hands_check;        /* ~hands_pos */
	uint32_t coil_next;          /* COIL_MARK | the coil end the next pulse drives */
	/* the time (face.c), saved once a second */
	uint32_t time_magic;
	uint32_t time_unix_s;        /* wall time when saved */
	uint32_t time_ms;            /* and its milliseconds */
	int32_t time_utc_offset_min;
	uint32_t time_check;
	/* sound settings (sound.c): SOUND_MAGIC << 16 | hourly chime (0xFF = none) << 8 | volume */
	uint32_t sound;
	uint32_t sound_check;        /* ~sound */
	/* the countdown timer and the stopwatch (timers.c), saved on every change */
	uint32_t tw_magic;
	uint32_t timer_end_s;        /* unix seconds; 0 = no timer */
	uint32_t timer_len_s;
	uint32_t watch_start_s;      /* unix seconds; 0 = no stopwatch */
	uint32_t watch_stop_s;       /* 0 = running */
	uint32_t tw_ms;              /* the three times' milliseconds, 10 bits each: end, start, stop */
	uint32_t tw_alarm;           /* the timer's sound (0xFF = a beep) */
	uint32_t tw_check;
};

BUILD_ASSERT(sizeof(struct retained) <= RETAINED_SIZE, "retained RAM is 256 bytes");

#define RETAINED ((volatile struct retained *)RETAINED_ADDR)
