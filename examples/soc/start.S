/* Tiny bare-metal program. All external addresses come from soc.toml. */
#include "soc.h"
    .section .text
    .option norvc
    .option norelax
    .globl _start
_start:
    li sp, SOC_SRAM_BASE + SOC_SRAM_SIZE
    addi sp, sp, -16
    li t0, 0x11223344
    sw t0, 0(sp)
    li t0, 0x89
    sb t0, 1(sp)
    lw t0, 0(sp)
    li t1, 0x11228944
    beq t0, t1, 8
    ebreak
    li t0, SOC_GPIO_OUTPUT
    li t1, 1
    sw t1, 0(t0)
    ecall
