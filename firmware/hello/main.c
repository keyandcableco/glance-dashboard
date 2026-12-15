/* Glance Clock test firmware "hello": our own code on the clock's nRF52832, built up a piece at a time.
 *
 * - Three short beeps at start; a short beep for each press of the side button (P0.25, active low).
 * - Timekeeping on the 32.768 kHz crystal (LFXO, P0.00/P0.01; falls back to the RC oscillator if the
 *   crystal doesn't start in 1 s) with RTC1 ticking at 8 Hz.
 * - Once a second: VDD, AIN0 (P0.02) and AIN2 (P0.04, likely the battery through a divider) on the SAADC,
 *   with stock's gains (1/6 for VDD and AIN2, 1/4 for AIN0) against the internal 0.6 V reference, and
 *   the P0 input levels (P0.11/P0.12: likely the charger's CHG and PG, pulled up as stock does).
 * - The external SPI flash (SPIM1: SCK P0.07, MOSI P0.08, MISO P0.06, CS P0.05, 8 MHz, mode 0, as stock):
 *   its JEDEC ID at start, and on request any range of it into a RAM buffer. The request is a mailbox in
 *   the status block that glance_flash.py extdump writes over SWD. Only read commands are ever sent:
 *   0xAB (release from deep power-down), 0x9F (JEDEC ID) and 0x03 (read). Nothing writes the chip.
 * - A status block at the start of RAM (0x20000000) that glance_flash.py peek reads over SWD:
 *   magic "HELO", version, ms since start (SysTick on HFINT), beeps, reset reason, watchdog seen, and
 *   from version 3 the RTC ticks, LFCLK status, crystal start time, button presses and the readings.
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
/* CLOCK (same base as POWER) */
#define CLOCK_TASKS_LFCLKSTART REG(0x40000008)
#define CLOCK_TASKS_LFCLKSTOP  REG(0x4000000C)
#define CLOCK_EVENTS_LFCLKSTARTED REG(0x40000104)
#define CLOCK_LFCLKSTAT     REG(0x40000418)
#define CLOCK_LFCLKSRC      REG(0x40000518)
/* RTC1 */
#define RTC1_TASKS_START    REG(0x40011000)
#define RTC1_COUNTER        REG(0x40011504)
#define RTC1_PRESCALER      REG(0x40011508)
/* SAADC */
#define SAADC               0x40007000
#define SAADC_REG(off)      REG(SAADC + (off))
#define SAADC_CH_PSELP(n)   REG(SAADC + 0x510 + 16 * (n))
#define SAADC_CH_PSELN(n)   REG(SAADC + 0x514 + 16 * (n))
#define SAADC_CH_CONFIG(n)  REG(SAADC + 0x518 + 16 * (n))
/* GPIO P0 */
#define P0_OUTSET           REG(0x50000508)
#define P0_OUTCLR           REG(0x5000050C)
#define P0_PIN_CNF(n)       REG(0x50000700 + 4 * (n))
#define P0_IN               REG(0x50000510)
/* SPIM1 */
#define SPIM1               0x40004000
#define SPIM1_REG(off)      REG(SPIM1 + (off))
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
#define PIN_BUTTON  25             /* side button, active low; stock: input, no pull (external pull-up) */
#define PIN_CHG     11             /* likely the charger's status lines; stock: input with pull-up */
#define PIN_PG      12
#define PIN_XF_SCK  7              /* external flash on SPIM1, pins from stock 1.6.7 */
#define PIN_XF_MOSI 8
#define PIN_XF_MISO 6
#define PIN_XF_CS   5
#define PIN_CNF_INPUT 0u           /* DIR input, input buffer connected, no pull */
#define PIN_CNF_INPUT_PULLUP 0xCu  /* DIR input, input buffer connected, pull-up */

#define CPU_HZ 64000000u           /* HFINT; SysTick runs on the processor clock */

#define VERSION 4

struct status {
    uint32_t magic;                /* 'H','E','L','O' in memory order: 0x4F4C4548 */
    uint32_t version;
    volatile uint32_t ms;
    volatile uint32_t beeps;
    uint32_t resetreas;
    uint32_t wdt_was_running;
    /* version 3 */
    volatile uint32_t rtc_ticks;   /* 8 Hz, since start */
    uint32_t lfclkstat;            /* CLOCK.LFCLKSTAT after start: bit 16 running, bits 0-1 source (1 = crystal) */
    uint32_t lfclkstat_before;     /* ... before we started it (the stock watchdog may hold the RC on) */
    uint32_t lfxo_start_ms;        /* how long the crystal took to start; 0xFFFFFFFF = fell back to RC */
    volatile uint32_t presses;     /* side button presses */
    volatile uint32_t p0_in;       /* P0 input levels at the last reading */
    volatile uint32_t vdd_mv;
    volatile uint32_t ain0_mv;     /* P0.02, at the pin */
    volatile uint32_t ain2_mv;     /* P0.04, at the pin */
    volatile uint32_t readings;    /* how many times the readings were taken (once a second) */
    /* version 4: external flash */
    uint32_t xf_jedec;             /* manufacturer << 16 | type << 8 | capacity; 0 = not read */
    volatile uint32_t xf_addr;     /* request: start address, written by the host */
    volatile uint32_t xf_len;      /* request: length, at most xf_buf_size */
    volatile uint32_t xf_seq_req;  /* the host bumps this after writing addr and len */
    volatile uint32_t xf_seq_done; /* the firmware copies seq_req here when the buffer holds the data */
    uint32_t xf_buf;               /* the buffer's address */
    uint32_t xf_buf_size;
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

/* --- external SPI flash (read only) --------------------------------------------------------------- */
#define XF_BUF_SIZE 16384
static uint8_t xf_buf[XF_BUF_SIZE] __attribute__((aligned(4)));
static uint8_t xf_cmd[4] __attribute__((aligned(4)));

/* One SPIM1 transfer: tx_len bytes out of xf_cmd (then ORC), rx_len bytes into rx. Bounded wait.
 * Returns 0 if it ended, -1 on a timeout (then the SPIM is stopped before anything else uses it). */
static int spim1_xfer(uint32_t tx_len, uint8_t *rx, uint32_t rx_len)
{
    SPIM1_REG(0x544) = (uint32_t)xf_cmd;       /* TXD.PTR */
    SPIM1_REG(0x548) = tx_len;                 /* TXD.MAXCNT */
    SPIM1_REG(0x534) = (uint32_t)rx;           /* RXD.PTR */
    SPIM1_REG(0x538) = rx_len;                 /* RXD.MAXCNT */
    SPIM1_REG(0x118) = 0;                      /* EVENTS_END */
    SPIM1_REG(0x010) = 1;                      /* TASKS_START */
    uint32_t start = status.ms;
    while (!SPIM1_REG(0x118) && status.ms - start < 10)
        wdt_feed();
    if (!SPIM1_REG(0x118)) {
        SPIM1_REG(0x104) = 0;                  /* EVENTS_STOPPED */
        SPIM1_REG(0x014) = 1;                  /* TASKS_STOP */
        start = status.ms;
        while (!SPIM1_REG(0x104) && status.ms - start < 10)
            wdt_feed();
        return -1;
    }
    SPIM1_REG(0x118) = 0;
    return 0;
}

static void xf_init(void)
{
    P0_OUTSET = 1u << PIN_XF_CS;
    P0_PIN_CNF(PIN_XF_CS) = PIN_CNF_OUTPUT;
    P0_OUTCLR = (1u << PIN_XF_SCK) | (1u << PIN_XF_MOSI);
    P0_PIN_CNF(PIN_XF_SCK) = 1u;               /* output, input buffer connected (as nrfx sets SCK) */
    P0_PIN_CNF(PIN_XF_MOSI) = PIN_CNF_OUTPUT;
    P0_PIN_CNF(PIN_XF_MISO) = PIN_CNF_INPUT;
    SPIM1_REG(0x508) = PIN_XF_SCK;             /* PSEL.SCK */
    SPIM1_REG(0x50C) = PIN_XF_MOSI;            /* PSEL.MOSI */
    SPIM1_REG(0x510) = PIN_XF_MISO;            /* PSEL.MISO */
    SPIM1_REG(0x524) = 0x80000000u;            /* FREQUENCY 8 Mbps */
    SPIM1_REG(0x554) = 0;                      /* CONFIG: MSB first, mode 0 */
    SPIM1_REG(0x5C0) = 0xFF;                   /* ORC: what goes out while only receiving */
    SPIM1_REG(0x500) = 7;                      /* ENABLE SPIM */

    static uint8_t id[4] __attribute__((aligned(4)));
    xf_cmd[0] = 0xAB;                          /* release from deep power-down (stock may leave it there) */
    P0_OUTCLR = 1u << PIN_XF_CS;
    spim1_xfer(1, id, 0);
    P0_OUTSET = 1u << PIN_XF_CS;
    wait_ms(2);
    xf_cmd[0] = 0x9F;                          /* JEDEC ID: 3 bytes after the command byte */
    P0_OUTCLR = 1u << PIN_XF_CS;
    spim1_xfer(1, id, 4);
    P0_OUTSET = 1u << PIN_XF_CS;
    status.xf_jedec = (uint32_t)id[1] << 16 | (uint32_t)id[2] << 8 | id[3];
    status.xf_buf = (uint32_t)xf_buf;
    status.xf_buf_size = XF_BUF_SIZE;
}

/* Serve a pending request: READ (0x03, 24-bit address) into xf_buf, 128 bytes per SPIM transfer
 * (the nRF52832's MAXCNT is 8 bits), CS held low across them. */
static uint32_t xf_refused_seq = 0xFFFFFFFFu;

static void xf_serve(void)
{
    uint32_t seq = status.xf_seq_req;
    if (seq == status.xf_seq_done || seq == xf_refused_seq)
        return;
    uint32_t addr = status.xf_addr, len = status.xf_len;
    if (len > XF_BUF_SIZE || addr > 0xFFFFFF || len % 128 != 0) {
        xf_refused_seq = seq;
        status.xf_seq_done = seq | 0x80000000u;   /* refused */
        return;
    }
    int bad = 0;
    xf_cmd[0] = 0x03;
    xf_cmd[1] = addr >> 16;
    xf_cmd[2] = addr >> 8;
    xf_cmd[3] = addr;
    P0_OUTCLR = 1u << PIN_XF_CS;
    bad |= spim1_xfer(4, xf_buf, 0);
    for (uint32_t off = 0; off < len && !bad; off += 128)
        bad |= spim1_xfer(0, xf_buf + off, 128);
    P0_OUTSET = 1u << PIN_XF_CS;
    if (bad) {
        xf_refused_seq = seq;
        status.xf_seq_done = seq | 0x80000000u;   /* a transfer timed out: the buffer isn't valid */
        return;
    }
    status.xf_seq_done = seq;
}

/* --- timekeeping -------------------------------------------------------------------------------- */
/* LFCLKSRC can only be changed while the LFCLK is stopped; the readback in lfclkstat says what really
 * runs. Every wait is bounded, so nothing here can hang with the watchdog fed. */
static void lfclk_start(void)
{
    status.lfclkstat_before = CLOCK_LFCLKSTAT;
    CLOCK_LFCLKSRC = 1;                        /* crystal */
    CLOCK_EVENTS_LFCLKSTARTED = 0;
    CLOCK_TASKS_LFCLKSTART = 1;
    uint32_t start = status.ms;
    while (!CLOCK_EVENTS_LFCLKSTARTED && status.ms - start < 1000)
        wdt_feed();
    if (CLOCK_EVENTS_LFCLKSTARTED) {
        status.lfxo_start_ms = status.ms - start;
    } else {
        status.lfxo_start_ms = 0xFFFFFFFFu;
        CLOCK_TASKS_LFCLKSTOP = 1;
        start = status.ms;
        while ((CLOCK_LFCLKSTAT & (1u << 16)) && status.ms - start < 100)
            wdt_feed();
        CLOCK_LFCLKSRC = 0;                    /* RC */
        CLOCK_EVENTS_LFCLKSTARTED = 0;
        CLOCK_TASKS_LFCLKSTART = 1;
        start = status.ms;
        while (!CLOCK_EVENTS_LFCLKSTARTED && status.ms - start < 1000)
            wdt_feed();
    }
    status.lfclkstat = CLOCK_LFCLKSTAT;
    RTC1_PRESCALER = 4095;                     /* 32768 / 4096 = 8 Hz; 24-bit counter wraps after 24 days */
    RTC1_TASKS_START = 1;
}

static uint32_t rtc_last;

static void rtc_update(void)
{
    uint32_t now = RTC1_COUNTER;
    status.rtc_ticks += (now - rtc_last) & 0xFFFFFF;
    rtc_last = now;
}

/* --- readings ------------------------------------------------------------------------------------ */
static int16_t saadc_result __attribute__((aligned(4)));

static void saadc_wait(uint32_t off)
{
    uint32_t start = status.ms;
    while (!SAADC_REG(off) && status.ms - start < 50)
        wdt_feed();
    SAADC_REG(off) = 0;
}

static void saadc_init(void)
{
    SAADC_REG(0x500) = 1;                      /* ENABLE */
    SAADC_REG(0x5F0) = 2;                      /* RESOLUTION 12 bit */
    SAADC_REG(0x5F4) = 0;                      /* no oversampling */
    SAADC_REG(0x5F8) = 0;                      /* SAMPLERATE: task-triggered */
    for (int n = 0; n < 8; n++)
        SAADC_CH_PSELP(n) = 0;                 /* all channels off */
    SAADC_REG(0x110) = 0;
    SAADC_REG(0x00C) = 1;                      /* TASKS_CALIBRATEOFFSET */
    saadc_wait(0x110);                         /* EVENTS_CALIBRATEDONE */
}

/* One single-ended sample of `psel` (1 = AIN0, 3 = AIN2, 9 = VDD) with gain 1/`div` (6 or 4), in mV. */
static uint32_t saadc_mv(uint32_t psel, uint32_t div)
{
    SAADC_CH_PSELP(0) = psel;
    SAADC_CH_PSELN(0) = 0;
    SAADC_CH_CONFIG(0) = ((div == 6 ? 0u : 2u) << 8)   /* GAIN 1/6 or 1/4 */
                       | (5u << 16);                    /* TACQ 40 us (high-impedance dividers) */
    SAADC_REG(0x62C) = (uint32_t)&saadc_result;        /* RESULT.PTR */
    SAADC_REG(0x630) = 1;                              /* RESULT.MAXCNT */
    SAADC_REG(0x100) = 0;
    SAADC_REG(0x000) = 1;                              /* TASKS_START */
    saadc_wait(0x100);                                 /* EVENTS_STARTED */
    SAADC_REG(0x104) = 0;
    SAADC_REG(0x004) = 1;                              /* TASKS_SAMPLE */
    saadc_wait(0x104);                                 /* EVENTS_END */
    SAADC_REG(0x114) = 0;
    SAADC_REG(0x008) = 1;                              /* TASKS_STOP */
    saadc_wait(0x114);                                 /* EVENTS_STOPPED */
    SAADC_CH_PSELP(0) = 0;
    int32_t r = saadc_result;
    if (r < 0)
        r = 0;
    return (uint32_t)r * 600u * div / 4096u;           /* 0.6 V reference, 12 bit */
}

static void take_readings(void)
{
    status.vdd_mv = saadc_mv(9, 6);
    status.ain0_mv = saadc_mv(1, 4);
    status.ain2_mv = saadc_mv(3, 6);
    status.p0_in = P0_IN;
    status.readings++;
}

int main(void)
{
    for (uint32_t *w = (uint32_t *)&status; w < (uint32_t *)(&status + 1); w++)
        *w = 0;                                /* the block is NOLOAD: clear what RAM held */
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

    status.rtc_ticks = 0;
    status.presses = 0;
    status.readings = 0;
    P0_PIN_CNF(PIN_BUTTON) = PIN_CNF_INPUT;
    P0_PIN_CNF(PIN_CHG) = PIN_CNF_INPUT_PULLUP;
    P0_PIN_CNF(PIN_PG) = PIN_CNF_INPUT_PULLUP;
    lfclk_start();
    rtc_last = RTC1_COUNTER;
    saadc_init();
    xf_init();

    wait_ms(500);
    sound_power_on();
    wait_ms(100);
    for (int i = 0; i < 3; i++) {
        beep(150);
        wait_ms(150);
    }
    uint32_t next_reading = status.ms;
    uint32_t low_since = 0;
    int held = 0;                              /* the press already counted */
    while (1) {
        rtc_update();
        xf_serve();
        if (status.ms >= next_reading) {
            take_readings();
            next_reading += 1000;
        }
        /* Button: counted once it has read low for 30 ms, again only after it reads high. */
        if (!(P0_IN & (1u << PIN_BUTTON))) {
            if (low_since == 0)
                low_since = status.ms ? status.ms : 1;
            else if (!held && status.ms - low_since >= 30) {
                held = 1;
                status.presses++;
                beep(60);
            }
        } else {
            low_since = 0;
            held = 0;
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
