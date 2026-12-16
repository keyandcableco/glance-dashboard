#pragma once
#include <stdbool.h>
#include <stdint.h>

struct sensors {
	uint16_t ain0_mv, ain1_mv, ain2_mv, vdd_mv;
	uint8_t inputs;          /* bit 0 = P0.11, 1 = P0.12, 2 = P0.29, 3 = button P0.25; 1 = high */
	uint32_t reads;          /* 0 = nothing read yet */
};

void sensors_get(struct sensors *s);
bool sensors_plugged(void);  /* the charger says input power is there */
int sensors_light_mv(void);  /* the light sensor's average, mV; -1 before the first read */
