#ifndef STM32_BOARD_H
#define STM32_BOARD_H
#include <stdbool.h>
#include <stdint.h>

/* STM32F103C8T6 (LQFP48): HSE=8 MHz (PD0/PD1), PLL=72 MHz,
   PA0 TIM2_CH1 PWM, PA1 button (PU), USART2 TX PA2 / RX PA3 (115200 8N1),
   PA4 status LED (active-high). PA13/PA14 SWD untouched. */
bool board_init(void);
uint32_t board_reset_flags(void);
void board_watchdog_start(void);
void board_watchdog_feed(void);
uint32_t board_millis(void);
bool board_button_pressed(void);
bool board_servo_write(void *context, uint16_t pulse_us);
void board_servo_stop(void *context);
void board_busy_led(bool on);
/* Safe fallback when external 8 MHz HSE fails: PWM stays off, PA4 blinks on HSI. */
void board_clock_fault_blink(void);
/* RX: -1=no byte, -2=data loss/error (discard partial line), otherwise 0..255. */
int board_serial_read(void);
uint32_t board_take_overflows(void);
/* Atomically enqueue a complete frame; bounded 1024-byte TX ring, never waits. */
bool board_serial_send(void *context, const char *frame);
/* ISR-only common byte sink for hardware UART or the separately built simulator. */
void board_rx_push(uint8_t byte, bool error);
#endif
