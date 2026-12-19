        .text
        .globl copy_aux
        .globl __rc2
        .globl __rc3
        .globl __rc4
        .globl __rc5
/* Copy 8K main shadow to $4000-$5FFF in auxiliary memory. 80STORE OFF,
 * RAMRD MAIN, ALTZP MAIN. No C code, stack in main, interrupts masked while
 * RAMWRT=AUX. RC2..RC5 are caller-saved under the LLVM-MOS C ABI. */
copy_aux:
        lda #$00
        sta __rc2
        lda #$60
        sta __rc3
        lda #$00
        sta __rc4
        lda #$40
        sta __rc5
        ldx #$20
        ldy #$00
        php
        sei
        sta $c005
1:
        lda (__rc2),y
        sta (__rc4),y
        iny
        bne 1b
        inc __rc3
        inc __rc5
        dex
        bne 1b
        sta $c004
        plp
        rts
