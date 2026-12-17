.syntax unified
.cpu cortex-m3
.thumb

.section .isr_vector,"a",%progbits
.global vector_table
vector_table:
    .word _estack
    .word Reset_Handler
    .word Default_Handler /* NMI */
    .word Default_Handler /* HardFault */
    .word Default_Handler /* MemManage */
    .word Default_Handler /* BusFault */
    .word Default_Handler /* UsageFault */
    .word 0, 0, 0, 0
    .word Default_Handler /* SVCall */
    .word Default_Handler /* DebugMon */
    .word 0
    .word Default_Handler /* PendSV */
    .word SysTick_Handler
    .rept 9
    .word Default_Handler
    .endr
#ifdef WOKWI_GPIO_RX
    .word EXTI3_IRQHandler
#else
    .word Default_Handler
#endif
    .rept 19
    .word Default_Handler
    .endr
#ifdef WOKWI_GPIO_RX
    .word TIM3_IRQHandler
#else
    .word Default_Handler
#endif
    .rept 8
    .word Default_Handler
    .endr
    .word USART2_IRQHandler
    .rept 4
    .word Default_Handler
    .endr

.section .text.Reset_Handler,"ax",%progbits
.thumb_func
.global Reset_Handler
Reset_Handler:
    ldr r0, =_sidata
    ldr r1, =_sdata
    ldr r2, =_edata
1:  cmp r1, r2
    bcs 2f
    ldr r3, [r0], #4
    str r3, [r1], #4
    b 1b
2:  ldr r1, =_sbss
    ldr r2, =_ebss
    movs r3, #0
3:  cmp r1, r2
    bcs 4f
    str r3, [r1], #4
    b 3b
4:  bl main
5:  b 5b

.section .text.Default_Handler,"ax",%progbits
.thumb_func
Default_Handler:
    /* On unexpected exception, disable TIM2 output before halting. */
    ldr r0, =0x40000020
    movs r1, #0
    str r1, [r0]
    cpsid i
6:  b 6b
.section .note.GNU-stack,"",%progbits
