/*
 * Keeping a bad image from sticking, so the clock can be closed up and updated over Bluetooth only.
 * - The watchdog: stock's (about 0.6 s) if it's still running, else ours, started here: 8 s, runs
 *   while the chip sleeps, pauses while a debugger halts it. It can't be stopped once started; it
 *   survives a soft reset (MCUboot's timer feeds it through a swap) and stops at a watchdog reset,
 *   so the next boot starts it again.
 * - The board's 100 ms timer (wdt_feed.c) feeds it only while this file's heartbeat, a thread at
 *   the lowest priority, has checked in within 5 s. A thread that spins starves the heartbeat, the
 *   watchdog runs out, and the chip resets.
 * - A new image, on test after an update, confirms itself only once it has run a minute with
 *   Bluetooth up and the heartbeat fresh (main.c). If it isn't confirmed 2 minutes after boot, it
 *   resets, and MCUboot swaps the old image back.
 */
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <zephyr/sys/printk.h>
#include <nrfx.h>
#include "health.h"

#define HEARTBEAT_MAX_MS 5000u
#define WDT_TIMEOUT_S 8u
#define DEADLINE_S 120

static atomic_t heartbeat_ms;
static atomic_t confirmed;

/* Overrides the board's weak one (wdt_feed.c). */
bool glance_wdt_may_feed(void)
{
	return (uint32_t)(k_uptime_get_32() - (uint32_t)atomic_get(&heartbeat_ms)) < HEARTBEAT_MAX_MS;
}

bool health_ok(void)
{
	return glance_wdt_may_feed();
}

static void heartbeat_thread(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		atomic_set(&heartbeat_ms, (atomic_val_t)k_uptime_get_32());
		k_msleep(1000);
	}
}
K_THREAD_DEFINE(heartbeat_tid, 512, heartbeat_thread, NULL, NULL, NULL,
		K_LOWEST_APPLICATION_THREAD_PRIO, 0, 0);

static void deadline_fn(struct k_timer *t)
{
	ARG_UNUSED(t);
	if (!atomic_get(&confirmed)) {
		printk("health: image not confirmed %d s after boot: resetting, MCUboot reverts it\n",
		       DEADLINE_S);
		NVIC_SystemReset();
	}
}
static K_TIMER_DEFINE(deadline_timer, deadline_fn, NULL);

void health_confirmed(void)
{
	atomic_set(&confirmed, 1);
}

static int health_init(void)
{
	atomic_set(&heartbeat_ms, (atomic_val_t)k_uptime_get_32());
	if (!(NRF_WDT->RUNSTATUS & 1)) {
		NRF_WDT->CONFIG = (WDT_CONFIG_SLEEP_Run << WDT_CONFIG_SLEEP_Pos) |
				  (WDT_CONFIG_HALT_Pause << WDT_CONFIG_HALT_Pos);
		NRF_WDT->CRV = WDT_TIMEOUT_S * 32768u - 1u;
		NRF_WDT->RREN = 1;
		NRF_WDT->TASKS_START = 1;
	}
	k_timer_start(&deadline_timer, K_SECONDS(DEADLINE_S), K_NO_WAIT);
	return 0;
}
SYS_INIT(health_init, APPLICATION, 0);
