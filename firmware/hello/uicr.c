/* UICR words the hello image writes (UICR is erased with the chip, so these are all it will hold).
 * Placed at 0x10001200 by the linker script.
 *   PSELRESET[0], [1] = 21 (P0.21 as the reset pin, connected), the same as the stock clock's UICR.
 *   APPROTECT = 0xFFFFFFFF: left erased. On this build code (E1, not hardened) that means unlocked.
 *   NFCPINS = 0xFFFFFFFE: P0.09 and P0.10 as GPIO (the speaker and amp enable), as in the stock UICR.
 */
#include <stdint.h>

__attribute__((section(".uicr"), used))
const uint32_t uicr_words[4] = {
    0x00000015,   /* 0x200 PSELRESET[0] */
    0x00000015,   /* 0x204 PSELRESET[1] */
    0xFFFFFFFF,   /* 0x208 APPROTECT: leave unprotected */
    0xFFFFFFFE,   /* 0x20C NFCPINS: GPIO */
};
