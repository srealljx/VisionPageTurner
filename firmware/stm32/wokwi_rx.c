#include "wokwi_rx.h"
#include "board.h"

#define R(a) (*(volatile uint32_t *)(a))
#define RCC_APB1ENR R(0x4002101cU)
#define GPIOA_IDR R(0x40010808U)
#define AFIO_EXTICR1 R(0x40010008U)
#define EXTI_IMR R(0x40010400U)
#define EXTI_RTSR R(0x40010408U)
#define EXTI_FTSR R(0x4001040cU)
#define EXTI_PR R(0x40010414U)
#define TIM3_CR1 R(0x40000400U)
#define TIM3_DIER R(0x4000040cU)
#define TIM3_SR R(0x40000410U)
#define TIM3_EGR R(0x40000414U)
#define TIM3_CNT R(0x40000424U)
#define TIM3_PSC R(0x40000428U)
#define TIM3_ARR R(0x4000042cU)
#define NVIC_ISER0 R(0xe000e100U)

static uint8_t byte_value, bits;

void wokwi_rx_init(void)
{
    RCC_APB1ENR |= 1U << 1; /* TIM3 at 72MHz, same APB1 timer domain as TIM2. */
    (void)RCC_APB1ENR;
    TIM3_CR1 = 0;
    TIM3_PSC = 71U;
    TIM3_ARR = 155U;
    TIM3_EGR = 1U;
    TIM3_SR = 0;
    TIM3_DIER = 1U;
    AFIO_EXTICR1 &= ~(15U << 12); /* EXTI3 = port A (PA3). */
    EXTI_RTSR &= ~(1U << 3);
    EXTI_FTSR |= 1U << 3;
    EXTI_PR = 1U << 3;
    EXTI_IMR |= 1U << 3;
    NVIC_ISER0 = (1U << 29) | (1U << 9); /* TIM3 IRQ29 and EXTI3 IRQ9. */
}

void EXTI3_IRQHandler(void)
{
    if (EXTI_PR & (1U << 3)) {
        EXTI_PR = 1U << 3;
        if ((TIM3_CR1 & 1U) == 0U && (GPIOA_IDR & (1U << 3)) == 0U) {
            EXTI_IMR &= ~(1U << 3);
            bits = byte_value = 0;
            TIM3_CR1 = 0;
            TIM3_DIER = 0;
            TIM3_ARR = 155U; /* First data bit at 1.5 * 104.167us. */
            TIM3_CNT = 0;
            TIM3_EGR = 1U;
            TIM3_SR = 0;
            R(0xe000e280U) = 1U << 29; /* Clear update-event pending IRQ. */
            TIM3_DIER = 1U;
            TIM3_CR1 = 1U;
        }
    }
}

void TIM3_IRQHandler(void)
{
    if ((TIM3_SR & 1U) == 0U) return;
    TIM3_SR = 0;
    bool high = (GPIOA_IDR & (1U << 3)) != 0U;
    if (bits < 8U) {
        if (high) byte_value |= (uint8_t)(1U << bits);
        bits++;
        TIM3_ARR = 103U; /* Sample each next bit after 104us. */
    } else {
        TIM3_CR1 = 0;
        board_rx_push(byte_value, !high); /* Reject a low stop bit. */
        EXTI_PR = 1U << 3;
        EXTI_IMR |= 1U << 3;
    }
}
