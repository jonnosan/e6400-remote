| sread: fast sound-memory read for EOS 4.63 (an E6400 with jonnosan's patched Classic EOS).
| Ours (MIT, see LICENSE); it calls into EOS at the addresses named in the .equ lines below.
| Uploaded by the monitor's poke to 0xF7BA00 (in the 32 KB reserved RAM) and set as gate "ext" (55 61-6F).
| Assemble: tools/build_sread.py (GNU m68k-elf-as/ld/objcopy, -Ttext 0xF7BA00); the bytes are in e64/ext/sread.py.
|
|   F0 18 21 dd 55 61 a0..a4 n0..n2 F7     read n bytes (1-16384) of sound memory from byte address a
| -> F0 18 21 dd 55 61 40 k0 k1 <data> F7   block k: 252 bytes (the last: the rest), 7 bytes packed as 8
| -> F0 18 21 dd 55 61 41 s0..s4 F7         the end: the 32-bit sum of the n bytes
| -> F0 18 21 dd 55 61 7F 00 F7             refused
|
| Sound memory is behind the voice chip's host port; EOS's own copy routine (COPY) reads it when bit 30 of the
| source address is set. Replies go out through EOS's SysEx sender (SEND), which has no flow control, so the routine
| waits for room in the 4 KB TX ring before each message (bounded by GUARD). It runs in the main loop, so the panel
| waits while it streams (16 KB: about 6 s).

        .equ    COPY,       0x10e17c
        .equ    SEND,       0x11249e
        .equ    DEVID,      0xf065bd
        .equ    TXRING,     0xf065ce
        .equ    BLOCK,      252
        .equ    MAXN,       16384
        .equ    ROOM,       3800
        .equ    GUARD,      0x800000
        .equ    RAW,        -600                | 256 bytes: one block read from sound memory
        .equ    OUT,        -336                | 300 bytes: one reply (18 21 dd 55 61 40 k k + 288 + F7 = 297)

| ---- sread(u8 *msg, int len): the 55 61 handler (gate 0) -------------------------------------------------------
        .globl  sread
sread:
        link    %a6, #-600
        movem.l %d2-%d7/%a2-%a4, -(%sp)
        movea.l 8(%a6), %a2             | msg: 55 61 a0..a4 n0..n2 F7
        cmpi.l  #11, 12(%a6)            | len counts the F7
        bne     refuse
        cmpi.b  #0x61, 1(%a2)
        bne     ignore
        lea     7(%a2), %a1             | a = 5 bytes from msg+2
        moveq   #5, %d1
        bsr     getv
        move.l  %d0, %d4                | d4 = sound address
        lea     10(%a2), %a1            | n = 3 bytes from msg+7
        moveq   #3, %d1
        bsr     getv
        move.l  %d0, %d5                | d5 = bytes left
        beq     refuse
        cmpi.l  #MAXN, %d5
        bhi     refuse
        moveq   #0, %d6                 | d6 = block number
        moveq   #0, %d7                 | d7 = sum

block:  move.l  %d5, %d2                | d2 = this block's size
        cmpi.l  #BLOCK, %d2
        bls.s   1f
        move.l  #BLOCK, %d2
1:      lea     RAW(%a6), %a0           | zero the block (the last group's padding)
        moveq   #63, %d0
2:      clr.l   (%a0)+
        dbra    %d0, 2b
        move.l  %d2, -(%sp)             | copy(RAW, a | 0x40000000, size)
        move.l  %d4, %d0
        bset    #30, %d0
        move.l  %d0, -(%sp)
        pea     RAW(%a6)
        jsr     (COPY).l
        lea     12(%sp), %sp
        lea     RAW(%a6), %a0           | the sum
        move.l  %d2, %d0
        subq.l  #1, %d0
3:      moveq   #0, %d1
        move.b  (%a0)+, %d1
        add.l   %d1, %d7
        dbra    %d0, 3b
        lea     OUT(%a6), %a3           | 18 21 dd 55 61 40 k0 k1
        move.b  #0x18, (%a3)+
        move.b  #0x21, (%a3)+
        move.b  (DEVID).l, (%a3)+
        move.b  #0x55, (%a3)+
        move.b  #0x61, (%a3)+
        move.b  #0x40, (%a3)+
        move.l  %d6, %d0
        andi.b  #0x7f, %d0
        move.b  %d0, (%a3)+
        move.l  %d6, %d0
        lsr.l   #7, %d0
        andi.b  #0x7f, %d0
        move.b  %d0, (%a3)+
        lea     RAW(%a6), %a0           | pack: groups of 7 bytes -> 8
        move.l  %d2, %d3
        addq.l  #6, %d3
        divu.w  #7, %d3
        subq.w  #1, %d3                 | d3.w = groups - 1
4:      movea.l %a3, %a1                | a1 = this group's top-bits byte
        addq.l  #1, %a3
        moveq   #0, %d1
        moveq   #0, %d0
5:      move.b  (%a0)+, (%a3)
        bclr    #7, (%a3)+              | Z = the top bit was 0
        beq.s   6f
        bset    %d0, %d1
6:      addq.b  #1, %d0
        cmpi.b  #7, %d0
        bne.s   5b
        move.b  %d1, (%a1)
        dbra    %d3, 4b
        move.b  #0xf7, (%a3)+
        bsr     emit
        tst.l   %d0
        bmi     done
        add.l   %d2, %d4
        sub.l   %d2, %d5
        addq.l  #1, %d6
        tst.l   %d5
        bne     block

        lea     OUT(%a6), %a3           | the end: 18 21 dd 55 61 41 s0..s4 F7
        move.b  #0x18, (%a3)+
        move.b  #0x21, (%a3)+
        move.b  (DEVID).l, (%a3)+
        move.b  #0x55, (%a3)+
        move.b  #0x61, (%a3)+
        move.b  #0x41, (%a3)+
        moveq   #4, %d1
7:      move.l  %d7, %d0
        andi.b  #0x7f, %d0
        move.b  %d0, (%a3)+
        lsr.l   #7, %d7
        dbra    %d1, 7b
        move.b  #0xf7, (%a3)+
        bsr     emit
        bra.s   done

refuse: lea     OUT(%a6), %a3           | 18 21 dd 55 61 7F 00 F7
        move.b  #0x18, (%a3)+
        move.b  #0x21, (%a3)+
        move.b  (DEVID).l, (%a3)+
        move.b  #0x55, (%a3)+
        move.b  #0x61, (%a3)+
        move.b  #0x7f, (%a3)+
        clr.b   (%a3)+
        move.b  #0xf7, (%a3)+
        bsr     emit
        bra.s   done
ignore: moveq   #0, %d0
done:   movem.l (%sp)+, %d2-%d7/%a2-%a4
        unlk    %a6
        rts

| emit: send OUT(a6)..a3 once the TX ring has room; d0 = 0, or -1 if it never had (clobbers d0, d1, d3, a0, a1)
emit:   move.l  %a3, %d0
        lea     OUT(%a6), %a0
        sub.l   %a0, %d0                | d0 = length
        move.l  #GUARD, %d1             | the wait's bound
8:      movea.l (TXRING).l, %a0
        move.l  (%a0), %d3
        add.l   %d0, %d3
        cmpi.l  #ROOM, %d3
        bls.s   9f
        subq.l  #1, %d1
        bne.s   8b
        moveq   #-1, %d0
        rts
9:      move.l  %d0, -(%sp)
        pea     OUT(%a6)
        jsr     (SEND).l
        addq.l  #8, %sp
        moveq   #0, %d0
        rts

| getv: d0 = the d1 7-bit bytes ending just before a1, LSB first (a1 = one past the most significant byte)
getv:   moveq   #0, %d0
1:      lsl.l   #7, %d0
        or.b    -(%a1), %d0
        subq.w  #1, %d1
        bne.s   1b
        rts

