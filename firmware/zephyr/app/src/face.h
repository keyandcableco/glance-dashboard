#pragma once

int face_start(void);      /* show the clock face (display scanning) */
void face_stop(void);      /* display off */
void face_toggle(void);    /* the side button */
#include <stdbool.h>
#include <stdint.h>
bool face_local_time(uint32_t *sec_of_day);   /* false until the time is set */
