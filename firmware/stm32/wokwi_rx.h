#ifndef WOKWI_RX_H
#define WOKWI_RX_H
/* Simulation-only GPIO UART receiver: PA3, 9600 8N1, EXTI3 + TIM3.
   Wokwi input measured at 9600 baud without USART RXNE in this model.
   Never linked into the default hardware-USART firmware. */
void wokwi_rx_init(void);
#endif
