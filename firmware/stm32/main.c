#include "board.h"
#include "demo_app.h"
#include "serial_protocol.h"
#include <stddef.h>
#ifdef PT_PERSISTENT
#include "config_store.h"
extern const config_store board_storage;
static bool save_config(const pt_config *c) { return store_save(&board_storage,c); }
#endif

int main(void)
{
    if (!board_init()) board_clock_fault_blink(); /* Clock failure: PWM never enabled, PA4 blinks. */
    /* Simulation parameters, not actual mechanical calibration. */
    const pt_driver driver = {board_servo_write, board_servo_stop, NULL};
    demo_app app;
    serial_protocol link;
    pt_config config = pt_defaults;
#ifdef PT_PERSISTENT
    bool loaded = store_load(&board_storage,&config);
#endif
    if (!demo_init(&app, &config, &driver, board_button_pressed(),
                   board_millis(), NULL, NULL) ||
        !sp_init(&link, &app.controller, board_serial_send, NULL)) {
        board_servo_stop(NULL);
        for (;;) {}
    }
#ifdef PT_PERSISTENT
    link.saved = loaded;
    link.save_config = save_config;
#endif
    link.reset_flags = board_reset_flags();
    board_watchdog_start();
    uint32_t fed = board_millis();
    for (;;) {
        uint32_t now = board_millis();
        /* Local button works only before OPEN claims serial ownership.
           Core is advanced at the same tick by sp_tick as well; no catch-up steps. */
        if (link.session == 0 && !link.link_failed)
            demo_tick(&app, board_button_pressed(), now);
        else {
            /* Never treat a button held during serial ownership as a fresh edge. */
            app.pending_press = false;
            app.stable_pressed = app.raw_pressed = board_button_pressed();
            app.changed_at = now;
        }
        sp_tick(&link, now);
        /* Bound work per iteration so a sender cannot starve motion/timeouts. */
        for (unsigned budget = 0; budget < 32; budget++) {
            int byte = board_serial_read();
            if (byte == -1) break;
            if (byte == -2) {
                app.controller.stats.overflow += board_take_overflows();
                sp_receive_lost(&link);
            }
            else sp_feed(&link, (uint8_t)byte, board_millis());
        }
        board_busy_led(demo_led(&app.controller, now));
        /* Never refresh from an ISR or with a stalled timebase. */
        if ((uint32_t)(now - fed) >= 100U) {
            board_watchdog_feed();
            fed = now;
        }
        __asm volatile ("wfi");
    }
}
