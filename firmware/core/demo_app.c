#include "demo_app.h"
#include <stddef.h>

static void emit(demo_app *a, demo_event event, pt_result result)
{
    if (a->log != NULL) a->log(a->log_context, event, &a->controller, result);
}

bool demo_init(demo_app *a, const pt_config *c, const pt_driver *d,
               bool pressed, uint32_t now, demo_log log, void *context)
{
    if (a == NULL) return false;
    if (!pt_init(&a->controller, c, d)) return false;
    a->raw_pressed = a->stable_pressed = pressed;
    a->changed_at = now;
    a->pending_press = false;
    a->pressed_at = now;
    a->log = log;
    a->log_context = context;
    emit(a, DEMO_STATE, PT_REJECT_NOT_READY);
    return true;
}

bool demo_led(const pt_controller *p, uint32_t now)
{
    uint32_t t = now % 1000U;
    if (p->state == PT_DISARMED) return false;
    if (p->state == PT_READY) return t < 70U;
    if (p->state != PT_FAULT) return true;
    if (p->error == PT_ERROR_LINK) return t < 100U || (t >= 200U && t < 300U);
    return t % 200U < 100U;
}

void demo_tick(demo_app *a, bool pressed, uint32_t now)
{
    pt_state previous = a->controller.state;
    pt_tick(&a->controller, now);
    if (pressed != a->raw_pressed) {
        a->raw_pressed = pressed;
        a->changed_at = now;
    }
    if (pressed != a->stable_pressed && (uint32_t)(now - a->changed_at) >= 30U) {
        a->stable_pressed = pressed;
        if (pressed) {
            if (a->controller.state == PT_DISARMED) {
                bool armed = pt_arm(&a->controller, now);
                emit(a, DEMO_ARM, armed ? PT_ACCEPTED : PT_REJECT_NOT_READY);
            } else if (a->controller.state == PT_READY) {
                a->pending_press = true;
                a->pressed_at = now;
            } else {
                emit(a, DEMO_TURN, PT_REJECT_BUSY);
            }
        }
    }
    if (a->pending_press) {
        bool held = (uint32_t)(now - a->pressed_at) >= 1200U;
        if (held || !a->stable_pressed || a->controller.state != PT_READY) {
            a->pending_press = false;
            if (a->controller.state == PT_READY && held) {
                a->controller.driver.stop_output(a->controller.driver.context);
                a->controller.state = PT_DISARMED;
                a->controller.has_id = false;
                a->controller.last_id = 0;
            } else if (a->controller.state == PT_READY) {
                uint32_t id = a->controller.has_id ? a->controller.last_id + 1U : 1U;
                pt_result result = pt_request(&a->controller, id, now);
                emit(a, DEMO_TURN, result);
            }
        }
    }
    if (a->controller.state != previous) emit(a, DEMO_STATE, PT_ACCEPTED);
}
