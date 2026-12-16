#pragma once

int face_start(void);      /* show the clock face (display scanning) */
void face_stop(void);      /* display off */
void face_toggle(void);    /* the side button */
bool face_showing(void);   /* on and scanning */
bool face_answer(void);    /* the button: answers a message, if one is up */
void face_wake(void);
void face_control(int on, int brightness);  /* Bluetooth: 1/0 on/off, 0..255; -1 = as is */      /* on, or kept on another 10 minutes (from any thread) */
#include <stdbool.h>
#include <stdint.h>
bool face_local_time(uint32_t *sec_of_day);   /* false until the time is set */
bool face_unix_ms(int64_t *ms);               /* false until the time is set */
