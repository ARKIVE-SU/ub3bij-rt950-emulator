/* SPDX-License-Identifier: 0BSD */
/* Linker script for a Radtel RT-950 Pro application (loaded by the stock bootloader at 0x08003000). */
MEMORY
{
  FLASH (rx)  : ORIGIN = 0x08003000, LENGTH = 1012K
  RAM   (rwx) : ORIGIN = 0x20000000, LENGTH = 96K
}

_estack = ORIGIN(RAM) + LENGTH(RAM);

SECTIONS
{
  .vectors ORIGIN(FLASH) :
  {
    KEEP(*(.vectors))
  } > FLASH

  /* The stock bootloader and tools/fwunpack.py look for "RT-950      " at app offset 0x3E0. */
  .model_tag ORIGIN(FLASH) + 0x3E0 :
  {
    KEEP(*(.model_tag))
  } > FLASH

  /* The 12 KB stock bootloader checks "RT-950      " at 0x080037E0 (app offset 0x7E0). */
  .boot_tag ORIGIN(FLASH) + 0x7E0 :
  {
    KEEP(*(.boot_tag))
  } > FLASH

  .text ORIGIN(FLASH) + 0x800 :
  {
    *(.text*)
    *(.rodata*)
    . = ALIGN(4);
    _etext = .;
  } > FLASH

  .data : AT(_etext)
  {
    . = ALIGN(4);
    _sdata = .;
    *(.data*)
    . = ALIGN(4);
    _edata = .;
  } > RAM
  _sidata = LOADADDR(.data);

  .bss (NOLOAD) :
  {
    . = ALIGN(4);
    _sbss = .;
    *(.bss*)
    *(COMMON)
    . = ALIGN(4);
    _ebss = .;
  } > RAM
}
