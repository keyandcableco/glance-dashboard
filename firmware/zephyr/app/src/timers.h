#pragma once
#include <stdbool.h>
#include <stdint.h>

struct timers_view {
	bool timer;              /* a countdown runs or has ended and is ringing */
	bool ringing;
	int64_t timer_end_ms;    /* unix ms */
	uint32_t timer_len_s;
	bool watch;              /* a stopwatch shows, running or stopped */
	bool watch_running;
	int64_t watch_start_ms;  /* unix ms */
	int64_t watch_stop_ms;
};

void timers_get(struct timers_view *v);
int timers_start(uint32_t seconds);   /* 0 cancels; -EAGAIN if the time isn't set */
int timers_watch(int op);             /* 2 start, 3 stop, 4 clear, 0 toggle */
void timers_resched(void);            /* after the time is set */
bool timers_answer(void);             /* a ringing timer: stop it (true if there was one) */
