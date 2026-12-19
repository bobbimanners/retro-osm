/* Preserve the SDK's $8F00 maximum SYS image and 4K software stack.
 * Standalone SYS program: use $1000-$1FFF as low graphics scratch.
 * Main DHGR page 2 stays at $4000; upper shadow half uses $6000.
 * Ordinary BSS remains between initialized low code and graphics. */
MEMORY {
    shadowram (rw) : ORIGIN = 0x1000, LENGTH = 0x1000
}
SECTIONS {
    .shadowlow 0x1000 (NOLOAD) : {
        KEEP(*(.shadowlow))
    } > shadowram
    .dhgr 0x4000 (NOLOAD) : {
        KEEP(*(.dhgr))
    } > c_writeable
    .hightext 0x7000 : {
        *(.hightext .hightext.*)
    } > c_readonly
} INSERT AFTER .bss;
ASSERT(ADDR(.shadowlow) == 0x1000, "low shadow must start at $1000")
ASSERT(SIZEOF(.shadowlow) == 0x1000, "low shadow must occupy 4 KiB")
ASSERT(ADDR(.dhgr) == 0x4000, "DHGR must start at $4000")
ASSERT(SIZEOF(.dhgr) == 0x3000, "DHGR and upper shadow must occupy 12 KiB")
ASSERT(ADDR(.hightext) == 0x7000, "upper code must follow graphics")
