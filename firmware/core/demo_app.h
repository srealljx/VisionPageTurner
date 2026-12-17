#ifndef DEMO_APP_H
#define DEMO_APP_H
#include "page_turner.h"

typedef enum { DEMO_STATE, DEMO_ARM, DEMO_TURN } demo_event;
typedef void (*demo_log)(void *context, demo_event event,
                         const pt_controller *controller, pt_result result);

typedef struct {
    pt_controller controller;
    bool raw_pressed, stable_pressed;
    uint32_t changed_at, pressed_at;
    bool pending_press;
    demo_log log;
    void *log_context;
} demo_app;

/* A held button at boot is seeded without acting: release, then press to arm. */
bool demo_init(demo_app *app, const pt_config *config, const pt_driver *driver,
               bool pressed_at_boot, uint32_t now, demo_log log, void *context);
bool demo_led(const pt_controller *p, uint32_t now);
/* First press arms. READY short release turns, hold 1200 ms disables PWM.
   Debounce 30 ms, no repeat on long hold; busy presses are not queued. */
void demo_tick(demo_app *app, bool pressed, uint32_t now);
#endif
