        .text
        .globl copy_aux
        .globl __rc2
        .globl __rc3
        .globl __rc4
        .globl __rc5
/* Copy split shadow $1000-$1FFF, $6000-$6FFF to $4000-$5FFF in aux.
 * 80STORE OFF,
 * RAMRD MAIN, ALTZP MAIN. No C code, stack in main, interrupts masked while
 * RAMWRT=AUX. RC2..RC5 are caller-saved under the LLVM-MOS C ABI. */
copy_aux:
        lda #$00
        sta __rc2
        lda #$10
        sta __rc3
        lda #$00
        sta __rc4
        lda #$40
        sta __rc5
        ldx #$10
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
        lda __rc5
        cmp #$60
        beq 2f
        lda #$60
        sta __rc3
        ldx #$10
        bne 1b
2:
        sta $c004
        plp
        rts
