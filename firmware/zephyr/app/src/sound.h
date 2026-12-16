#pragma once

int sound_init(void);                     /* the sound pins and PWM1; call once at boot */
void beep(uint32_t ms);                   /* about 2 kHz, blocking */
void sound_play(unsigned int n);          /* stock's sound n from the external flash, queued */
void numbers_set(unsigned int per_mille); /* hour-number LEDs: 0 = off .. 1000 = full */
