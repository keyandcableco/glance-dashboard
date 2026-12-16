/*
 * Feeding the stock watchdog, built into every image for this board (MCUboot and the app).
 * The stock firmware leaves the WDT running (about 0.6 s, RREN = 1); it survives a soft reset and
 * can't be stopped or reconfigured, only fed. A watchdog reset stops it, so a missed feed costs
 * one reset, not a loop. Fed once at the earliest init, then every 100 ms from a kernel timer
 * (interrupt context, so it also runs during MCUboot's signature check). The app can hold the
 * timer's feed back by overriding glance_wdt_may_feed (app/src/health.c: a heartbeat).
 */
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <stdbool.h>
#include <nrfx.h>

#define WDT_RELOAD 0x6E524635u

static void glance_wdt_feed(void)
{
	if (NRF_WDT->RUNSTATUS & 1) {
		uint32_t en = NRF_WDT->RREN;

		for (int i = 0; i < 8; i++) {
			if (en & (1u << i)) {
				NRF_WDT->RR[i] = WDT_RELOAD;
			}
		}
	}
}

static int glance_wdt_early(void)
{
	glance_wdt_feed();
	return 0;
}
SYS_INIT(glance_wdt_early, EARLY, 0);

__weak bool glance_wdt_may_feed(void)
{
	return true;
}

static void glance_wdt_timer_fn(struct k_timer *t)
{
	ARG_UNUSED(t);
	if (glance_wdt_may_feed()) {
		glance_wdt_feed();
	}
}
K_TIMER_DEFINE(glance_wdt_timer, glance_wdt_timer_fn, NULL);

static int glance_wdt_start(void)
{
	glance_wdt_feed();
	k_timer_start(&glance_wdt_timer, K_NO_WAIT, K_MSEC(100));
	return 0;
}
SYS_INIT(glance_wdt_start, POST_KERNEL, 0);
