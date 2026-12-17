#include "board.h"
#include <stddef.h>
#ifdef WOKWI_GPIO_RX
#include "wokwi_rx.h"
#endif

/* STM32F103 register addresses and bit fields: ST RM0008.
   Kept here, outside the reusable control core. No external HAL dependency. */
#define REG(address) (*(volatile uint32_t *)(address))
#define RCC_CR       REG(0x40021000U)
#define RCC_CFGR     REG(0x40021004U)
#define RCC_APB2ENR  REG(0x40021018U)
#define RCC_APB1ENR  REG(0x4002101cU)
#define FLASH_ACR    REG(0x40022000U)
#define GPIOA_CRL    REG(0x40010800U)
#define GPIOA_IDR    REG(0x40010808U)
#define GPIOA_BSRR   REG(0x40010810U)
#define TIM2_CR1     REG(0x40000000U)
#define TIM2_EGR     REG(0x40000014U)
#define TIM2_CCMR1   REG(0x40000018U)
#define TIM2_CCER    REG(0x40000020U)
#define TIM2_CNT     REG(0x40000024U)
#define TIM2_PSC     REG(0x40000028U)
#define TIM2_ARR     REG(0x4000002cU)
#define TIM2_CCR1    REG(0x40000034U)
#define USART2_SR   REG(0x40004400U)
#define USART2_DR   REG(0x40004404U)
#define USART2_BRR  REG(0x40004408U)
#define USART2_CR1  REG(0x4000440cU)
#define SYST_CSR    REG(0xe000e010U)
#define SYST_RVR    REG(0xe000e014U)
#define SYST_CVR    REG(0xe000e018U)
#define SCB_VTOR    REG(0xe000ed08U)
#define NVIC_ISER1  REG(0xe000e104U)

#define RX_CAP 128U
#define TX_CAP 1024U
static volatile uint8_t rx_buffer[RX_CAP], tx_buffer[TX_CAP];
static volatile uint16_t rx_head, rx_tail, tx_head, tx_tail;
static volatile bool rx_lost;
static volatile uint32_t overflows;

static volatile uint32_t ticks;

static bool wait_mask(volatile uint32_t *reg, uint32_t mask, uint32_t value)
{
    for (uint32_t limit = 0; limit < 1000000U; limit++)
        if ((*reg & mask) == value) return true;
    return false;
}

#define RCC_CSR REG(0x40021024U)
#define IWDG_KR REG(0x40003000U)
#define IWDG_PR REG(0x40003004U)
#define IWDG_RLR REG(0x40003008U)
#define IWDG_SR REG(0x4000300cU)

uint32_t board_reset_flags(void)
{
    uint32_t flags = RCC_CSR & 0xfc000000U;
    RCC_CSR |= 1U << 24;
    return flags;
}

void board_watchdog_feed(void)
{
#ifndef WOKWI_GPIO_RX
    IWDG_KR = 0xaaaa;
#endif
}

void board_watchdog_start(void)
{
#ifndef WOKWI_GPIO_RX
    /* Nominal 2 s at 40 kHz LSI. Hardware timeout varies with LSI. */
    IWDG_KR = 0xcccc;
    IWDG_KR = 0x5555;
    IWDG_PR = 4U;
    IWDG_RLR = 1249U;
    if (!wait_mask(&IWDG_SR, 3U, 0U)) {
        board_servo_stop(NULL);
        for (;;) {} /* allow watchdog reset */
    }
    board_watchdog_feed();
#endif
}

bool board_init(void)
{
    SCB_VTOR = 0x08000000U;
    RCC_CR |= 1U << 16; /* HSE on, 8 MHz on virtual Blue Pill. */
    if (!wait_mask(&RCC_CR, 1U << 17, 1U << 17)) return false;
    FLASH_ACR = (1U << 4) | 2U; /* Prefetch, two wait states before 72 MHz. */
    RCC_CFGR = (7U << 18) | (1U << 16) | (4U << 8); /* PLL x9, HSE, APB1 /2. */
    RCC_CR |= 1U << 24;
    if (!wait_mask(&RCC_CR, 1U << 25, 1U << 25)) return false;
    RCC_CFGR |= 2U;
    if (!wait_mask(&RCC_CFGR, 3U << 2, 2U << 2)) return false;

    RCC_APB2ENR |= (1U << 0) | (1U << 2); /* AFIO and GPIOA. */
    RCC_APB1ENR |= (1U << 0) | (1U << 17); /* TIM2 (72MHz) and USART2 (36MHz). */
    GPIOA_BSRR = (1U << 1) | (1U << 3) | (1U << 20); /* PA1/PA3 pull-up; PA4 LED off. */
    GPIOA_CRL = (GPIOA_CRL & ~0x000fffffU) | 0x00028a8aU;
    /* PA0 TIM2_CH1 AF_PP; PA1 button PU; PA2 TX AF_PP; PA3 RX PU; PA4 LED PP 2MHz. */

    TIM2_CR1 = 1U << 7; /* ARR preload, stopped until explicit arm. */
    TIM2_PSC = 71U;
    TIM2_ARR = 19999U;
    TIM2_CCR1 = 0;
    TIM2_CCMR1 = (6U << 4) | (1U << 3); /* PWM1 and CCR1 preload. */
    TIM2_CCER = 0;
    TIM2_EGR = 1;
    USART2_BRR = 313U; /* 36MHz APB1 / 115200 = 312.5 -> 313 (0.16% err). */
#ifdef WOKWI_GPIO_RX
    USART2_CR1 = (1U << 13) | (1U << 3); /* Hardware TX; dedicated GPIO RX below. */
    wokwi_rx_init();
#else
    USART2_CR1 = (1U << 13) | (1U << 5) | (1U << 3) | (1U << 2);
#endif
    NVIC_ISER1 = 1U << 6; /* USART2 IRQ38: RXNE/error and TXE, no HAL/DMA. */
    SYST_RVR = 72000U - 1U;
    SYST_CVR = 0;
    SYST_CSR = 7U; /* CPU clock, interrupt, enable -> 1ms. */
    return true;
}

void SysTick_Handler(void) { ticks++; }
uint32_t board_millis(void) { return ticks; }
bool board_button_pressed(void) { return (GPIOA_IDR & (1U << 1)) == 0U; }

bool board_servo_write(void *context, uint16_t pulse_us)
{
    (void)context;
    /* Extra board-level bound, not a mechanical calibration. */
    if (pulse_us < 1000U || pulse_us > 2000U) return false;
    TIM2_CCR1 = pulse_us;
    if ((TIM2_CR1 & 1U) == 0U) {
        TIM2_CNT = 0;
        TIM2_EGR = 1;
        TIM2_CCER = 1U;
        TIM2_CR1 |= 1U;
    }
    return true;
}

void board_servo_stop(void *context)
{
    (void)context;
    TIM2_CCER = 0;
    TIM2_CR1 &= ~1U;
}

void board_busy_led(bool on) { GPIOA_BSRR = on ? (1U << 4) : (1U << 20); }

void board_clock_fault_blink(void)
{
    /* Runs on default 8 MHz HSI if HSE/PLL failed; TIM2 PWM is never enabled. */
    RCC_APB2ENR |= (1U << 2);
    (void)RCC_APB2ENR;
    GPIOA_CRL = (GPIOA_CRL & ~(0xfU << 16)) | (2U << 16); /* PA4 GP_PP 2MHz. */
    for (;;) {
        GPIOA_BSRR = 1U << 4;
        for (volatile uint32_t d = 0; d < 200000U; d++) {}
        GPIOA_BSRR = 1U << 20;
        for (volatile uint32_t d = 0; d < 200000U; d++) {}
    }
}

static uint32_t irq_lock(void)
{
    uint32_t previous;
    __asm volatile ("mrs %0, primask\ncpsid i" : "=r"(previous) : : "memory");
    return previous;
}

static void irq_restore(uint32_t previous)
{
    __asm volatile ("msr primask, %0" : : "r"(previous) : "memory");
}

void board_rx_push(uint8_t byte, bool error)
{
    if (error) rx_lost = true;
    else {
        uint16_t next = (uint16_t)((rx_head + 1U) & (RX_CAP - 1U));
        if (next == rx_tail) { rx_lost = true; overflows++; }
        else { rx_buffer[rx_head] = byte; rx_head = next; }
    }
}

void USART2_IRQHandler(void)
{
    uint32_t status = USART2_SR;
#ifndef WOKWI_GPIO_RX
    if (status & ((1U << 5) | 15U)) {
        uint8_t byte = (uint8_t)USART2_DR; /* SR then DR clears RXNE/ORE/FE/NE/PE. */
        board_rx_push(byte, (status & 15U) != 0U);
    }
#endif
    if ((status & (1U << 7)) && (USART2_CR1 & (1U << 7))) {
        if (tx_head == tx_tail) USART2_CR1 &= ~(1U << 7);
        else {
            USART2_DR = tx_buffer[tx_tail];
            tx_tail = (uint16_t)((tx_tail + 1U) & (TX_CAP - 1U));
        }
    }
}

uint32_t board_take_overflows(void)
{
    uint32_t mask = irq_lock(), count = overflows;
    overflows = 0;
    irq_restore(mask);
    return count;
}

int board_serial_read(void)
{
    uint32_t mask = irq_lock();
    int value = -1;
    if (rx_lost) {
        rx_lost = false;
        rx_tail = rx_head;
        value = -2;
    } else if (rx_head != rx_tail) {
        value = rx_buffer[rx_tail];
        rx_tail = (uint16_t)((rx_tail + 1U) & (RX_CAP - 1U));
    }
    irq_restore(mask);
    return value;
}

bool board_serial_send(void *context, const char *frame)
{
    (void)context;
    size_t length = 0;
    while (frame[length]) { if (++length >= TX_CAP) return false; }
    uint32_t mask = irq_lock();
    unsigned free_bytes = (tx_tail - tx_head - 1U) & (TX_CAP - 1U);
    if (length > free_bytes) { irq_restore(mask); return false; }
    for (size_t i = 0; i < length; i++) {
        tx_buffer[tx_head] = (uint8_t)frame[i];
        tx_head = (uint16_t)((tx_head + 1U) & (TX_CAP - 1U));
    }
    USART2_CR1 |= 1U << 7;
    irq_restore(mask);
    return true;
}
