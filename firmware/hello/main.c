/* Glance Clock test firmware "hello": proves our own code runs on the clock's nRF52832.
 *
 * - Three short beeps at start, then one beep every 30 s for the first 5 minutes, then quiet.
 * - A status block at the start of RAM (0x20000000) that glance_flash.py peek reads over SWD:
 *   magic "HELO", firmware version, milliseconds since start, beeps played, reset reason, and whether
 *   the watchdog was found running (it is fed if so).
 *
 * Touches only what stock 1.6.7 switches on to play a sound (watched over SWD while it played Bells,
 * 2026-12-15; version 1 without P0.15 and PWM1 stayed silent): P0.09 (speaker, PWM0), P0.10 (amp enable,
 * high around each sound), P0.15 (goes high when a sound starts and stays high) and PWM1 on P0.13 (stock
 * starts it at the first sound: inverted pin, top 1023, value 0x178). Every other pin stays as reset leaves
 * it (input, disconnected), so the LED drivers stay blanked by their own pull-ups and the hands' stepper
 * is not driven.
 * P0.09 and P0.10 are the NFC pins: the image sets UICR.NFCPINS to GPIO (see uicr.c).
 *
 * Timing is SysTick with the CPU spinning, never WFI: on the nRF52 the CPU clock (and SysTick with it)
 * stops in WFI sleep, which only a debugger's power request hides. Spinning costs a few mA; fine here.
 *
 * Bare metal, no SDK. Register offsets checked against Nordic's nrfx v3.4.0 mdk/nrf52.h and
 * nrf52_bitfields.h. No chip errata workarounds (Nordic's system_nrf52.c has them): fine for a test.
 */
#include <stdint.h>

#define REG(addr) (*(volatile uint32_t *)(addr))

/* POWER */
#define POWER_RESETREAS     REG(0x40000400)
/* GPIO P0 */
#define P0_OUTSET           REG(0x50000508)
#define P0_OUTCLR           REG(0x5000050C)
#define P0_PIN_CNF(n)       REG(0x50000700 + 4 * (n))
/* PWM0 */
#define PWM0                0x4001C000
#define PWM0_TASKS_STOP     REG(PWM0 + 0x004)
#define PWM0_TASKS_SEQSTART0 REG(PWM0 + 0x008)
#define PWM0_EVENTS_STOPPED REG(PWM0 + 0x104)
#define PWM0_EVENTS_LOOPSDONE REG(PWM0 + 0x11C)
#define PWM0_SHORTS         REG(PWM0 + 0x200)
#define PWM0_ENABLE         REG(PWM0 + 0x500)
#define PWM0_MODE           REG(PWM0 + 0x504)
#define PWM0_COUNTERTOP     REG(PWM0 + 0x508)
#define PWM0_PRESCALER      REG(PWM0 + 0x50C)
#define PWM0_DECODER        REG(PWM0 + 0x510)
#define PWM0_LOOP           REG(PWM0 + 0x514)
#define PWM0_SEQ_PTR(n)     REG(PWM0 + 0x520 + 0x20 * (n))
#define PWM0_SEQ_CNT(n)     REG(PWM0 + 0x524 + 0x20 * (n))
#define PWM0_SEQ_REFRESH(n) REG(PWM0 + 0x528 + 0x20 * (n))
#define PWM0_SEQ_ENDDELAY(n) REG(PWM0 + 0x52C + 0x20 * (n))
#define PWM0_PSEL_OUT0      REG(PWM0 + 0x560)
/* PWM1: same register layout */
#define PWM1                0x40021000
#define PWM1_REG(off)       REG(PWM1 + (off))
/* WDT */
#define WDT_RUNSTATUS       REG(0x40010400)
#define WDT_RREN            REG(0x40010508)
#define WDT_RR(n)           REG(0x40010600 + 4 * (n))
#define WDT_RELOAD          0x6E524635u
/* SysTick */
#define SYST_CSR            REG(0xE000E010)
#define SYST_RVR            REG(0xE000E014)
#define SYST_CVR            REG(0xE000E018)

#define PIN_SPEAKER 9
#define PIN_AMP_EN  10
#define PIN_SOUND_ON 15            /* stock sets it high when a sound starts */
#define PIN_PWM1    13             /* stock's PWM1 output, inverted */
#define PIN_CNF_OUTPUT 3u          /* DIR output, input buffer disconnected, no pull, S0S1 */

#define CPU_HZ 64000000u           /* HFINT; SysTick runs on the processor clock */

#define VERSION 2

struct status {
    uint32_t magic;                /* 'H','E','L','O' in memory order: 0x4F4C4548 */
    uint32_t version;
    volatile uint32_t ms;
    volatile uint32_t beeps;
    uint32_t resetreas;
    uint32_t wdt_was_running;
};

/* Placed first in RAM by the linker script (section .status). */
__attribute__((section(".status"))) struct status status;

/* PWM: 16 MHz, top 64 = a 250 kHz carrier, as the stock firmware uses. A tone is two duty values,
 * 32 + A and 32 - A, each held 62 carrier periods (248 us): about 2.0 kHz. A = 16 is half of full swing. */
#define TOP 64
#define AMPLITUDE 16
#define HOLD 62
static uint16_t tone[2] __attribute__((aligned(4))) = { TOP / 2 + AMPLITUDE, TOP / 2 - AMPLITUDE };

/* PWM1 as stock leaves it once a sound has played: P0.13, 16 MHz, up, top 1023, one value 0x178 played
 * once; after the sequence the PWM keeps the last value. Its pin is configured inverted (idle high). */
static uint16_t pwm1_value[1] __attribute__((aligned(4))) = { 0x0178 };

static void sound_power_on(void)
{
    P0_OUTSET = 1u << PIN_SOUND_ON;
    P0_PIN_CNF(PIN_SOUND_ON) = PIN_CNF_OUTPUT;
    P0_OUTSET = 1u << PIN_PWM1;
    P0_PIN_CNF(PIN_PWM1) = PIN_CNF_OUTPUT;
    PWM1_REG(0x560) = PIN_PWM1;                /* PSEL.OUT[0], connected */
    PWM1_REG(0x500) = 1;                       /* ENABLE */
    PWM1_REG(0x504) = 0;                       /* MODE up */
    PWM1_REG(0x50C) = 0;                       /* PRESCALER 16 MHz */
    PWM1_REG(0x508) = 1023;                    /* COUNTERTOP */
    PWM1_REG(0x510) = 0;                       /* DECODER common, refresh count */
    PWM1_REG(0x520) = (uint32_t)pwm1_value;    /* SEQ[0].PTR */
    PWM1_REG(0x524) = 1;                       /* SEQ[0].CNT */
    PWM1_REG(0x528) = 0;                       /* SEQ[0].REFRESH */
    PWM1_REG(0x52C) = 0;                       /* SEQ[0].ENDDELAY */
    PWM1_REG(0x514) = 0;                       /* LOOP off */
    PWM1_REG(0x200) = 0;                       /* no shorts */
    PWM1_REG(0x008) = 1;                       /* TASKS_SEQSTART[0] */
}

static void wdt_feed(void)
{
    if (WDT_RUNSTATUS & 1) {
        status.wdt_was_running = 1;
        uint32_t en = WDT_RREN;
        for (int i = 0; i < 8; i++)
            if (en & (1u << i))
                WDT_RR(i) = WDT_RELOAD;
    }
}

void SysTick_Handler(void)
{
    status.ms++;
}

static void wait_ms(uint32_t n)
{
    uint32_t start = status.ms;
    while (status.ms - start < n)
        wdt_feed();
}

/* One tone of about `ms` milliseconds (each loop is one tone period, about 0.5 ms; seq 0 and seq 1
 * both play the two values, so a loop is two periods, about 1 ms). */
static void beep(uint32_t ms)
{
    P0_OUTSET = 1u << PIN_AMP_EN;
    wait_ms(5);                                /* let the amp start up */
    PWM0_PSEL_OUT0 = PIN_SPEAKER;              /* CONNECT bit 31 = 0: connected */
    PWM0_ENABLE = 1;
    PWM0_MODE = 0;                             /* up */
    PWM0_PRESCALER = 0;                        /* 16 MHz */
    PWM0_COUNTERTOP = TOP;
    PWM0_DECODER = 0;                          /* common load, refresh count */
    for (int n = 0; n < 2; n++) {
        PWM0_SEQ_PTR(n) = (uint32_t)tone;
        PWM0_SEQ_CNT(n) = 2;
        PWM0_SEQ_REFRESH(n) = HOLD - 1;
        PWM0_SEQ_ENDDELAY(n) = 0;
    }
    PWM0_LOOP = ms;
    PWM0_SHORTS = 1u << 4;                     /* LOOPSDONE -> STOP */
    PWM0_EVENTS_LOOPSDONE = 0;
    PWM0_EVENTS_STOPPED = 0;
    PWM0_TASKS_SEQSTART0 = 1;
    uint32_t start = status.ms;
    while (!PWM0_EVENTS_STOPPED && status.ms - start < ms + 100)
        wdt_feed();
    PWM0_TASKS_STOP = 1;
    PWM0_ENABLE = 0;
    PWM0_PSEL_OUT0 = 0xFFFFFFFFu;              /* disconnected; the pin falls back to its GPIO setting */
    P0_OUTCLR = 1u << PIN_SPEAKER;
    P0_OUTCLR = 1u << PIN_AMP_EN;
    status.beeps++;
}

int main(void)
{
    status.magic = 0x4F4C4548;                 /* "HELO" */
    status.version = VERSION;
    status.ms = 0;
    status.beeps = 0;
    status.resetreas = POWER_RESETREAS;
    POWER_RESETREAS = status.resetreas;        /* write 1s to clear what was read */
    status.wdt_was_running = 0;
    wdt_feed();

    P0_OUTCLR = (1u << PIN_SPEAKER) | (1u << PIN_AMP_EN);
    P0_PIN_CNF(PIN_SPEAKER) = PIN_CNF_OUTPUT;
    P0_PIN_CNF(PIN_AMP_EN) = PIN_CNF_OUTPUT;

    SYST_RVR = CPU_HZ / 1000 - 1;
    SYST_CVR = 0;
    SYST_CSR = 7;                              /* processor clock, interrupt, enable */

    wait_ms(500);
    sound_power_on();
    wait_ms(100);
    for (int i = 0; i < 3; i++) {
        beep(150);
        wait_ms(150);
    }
    uint32_t next_beep = 30000;
    while (1) {
        if (next_beep <= 5 * 60 * 1000 && status.ms >= next_beep) {
            beep(150);
            next_beep += 30000;
        }
        wdt_feed();
    }
}

/* --- startup ------------------------------------------------------------------------------------- */
extern uint32_t _sidata, _sdata, _edata, _sbss, _ebss, _estack;

void Reset_Handler(void)
{
    uint32_t *src = &_sidata, *dst = &_sdata;
    while (dst < &_edata)
        *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss; )
        *dst++ = 0;
    main();
    while (1) {}
}

void Default_Handler(void)
{
    while (1) {
        wdt_feed();
    }
}

/* Cortex-M4 core vectors only; no peripheral interrupt is enabled. A fault parks in Default_Handler,
 * which keeps feeding the watchdog so a hang shows as a frozen ms counter, not a reset loop. */
__attribute__((section(".vectors"), used))
void (*const vectors[16])(void) = {
    (void (*)(void))&_estack,
    Reset_Handler,
    Default_Handler,   /* NMI */
    Default_Handler,   /* HardFault */
    Default_Handler,   /* MemManage */
    Default_Handler,   /* BusFault */
    Default_Handler,   /* UsageFault */
    0, 0, 0, 0,
    Default_Handler,   /* SVCall */
    Default_Handler,   /* DebugMon */
    0,
    Default_Handler,   /* PendSV */
    SysTick_Handler,
};
