/* Add to the SDK Apple II linker script, not replace it.
 * Reserve hardware page 2 followed by its auxiliary shadow, before
 * normal BSS. Place selected functions above the two graphics banks.
 * Keep the SDK entry/CRT and ordinary text below $4000. The raw SYS
 * image can contain padding to reach the high code. */
SECTIONS {
    .dhgr 0x4000 (NOLOAD) : {
        KEEP(*(.dhgr))
    } > c_writeable
    .hightext 0x8000 : {
        *(.hightext .hightext.*)
    } > c_readonly
} INSERT BEFORE .bss;
ASSERT(ADDR(.dhgr) == 0x4000, "DHGR must start at $4000")
ASSERT(SIZEOF(.dhgr) == 0x4000, "DHGR main and shadow must occupy 16 KiB")
ASSERT(ADDR(.hightext) == 0x8000, "high code must follow graphics")
