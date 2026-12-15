/* nRF52832 QFAA: 512 KB flash, 64 KB RAM. No bootloader, no SoftDevice: the image starts at 0. */
MEMORY
{
    FLASH (rx)  : ORIGIN = 0x00000000, LENGTH = 512K
    RAM   (rwx) : ORIGIN = 0x20000000, LENGTH = 64K
    UICR  (r)   : ORIGIN = 0x10001200, LENGTH = 16
}

_estack = ORIGIN(RAM) + LENGTH(RAM);
ENTRY(Reset_Handler)

SECTIONS
{
    .text :
    {
        KEEP(*(.vectors))
        *(.text*)
        *(.rodata*)
        . = ALIGN(4);
    } > FLASH

    /* The status block first in RAM, at 0x20000000, where glance_flash.py peek looks. */
    .status (NOLOAD) :
    {
        KEEP(*(.status))
        . = ALIGN(4);
    } > RAM

    .data :
    {
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > RAM AT > FLASH
    _sidata = LOADADDR(.data);

    .bss (NOLOAD) :
    {
        _sbss = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > RAM

    .uicr :
    {
        KEEP(*(.uicr))
    } > UICR

    /DISCARD/ : { *(.ARM.exidx*) *(.comment) }
}
