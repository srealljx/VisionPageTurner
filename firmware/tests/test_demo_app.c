#include "demo_app.h"
#include <assert.h>
#include <stdio.h>

static unsigned writes, stops, accepts, busy;
static bool write_pulse(void *ctx, uint16_t pulse)
{
    (void)ctx;
    assert(pulse >= 1000 && pulse <= 2000);
    writes++;
    return true;
}
static void stop(void *ctx) { (void)ctx; stops++; }
static void log_event(void *ctx, demo_event event, const pt_controller *p, pt_result result)
{
    (void)ctx; (void)p;
    if (event == DEMO_TURN && result == PT_ACCEPTED) accepts++;
    if (event == DEMO_TURN && result == PT_REJECT_BUSY) busy++;
}
static void init(demo_app *a, bool pressed)
{
    const pt_config c = {1000, 2000, 1500, 1700, 100, 20, 50, 40, 50, 1000, 0, 0, 0, PT_LINEAR};
    const pt_driver d = {write_pulse, stop, NULL};
    writes = stops = accepts = busy = 0;
    assert(demo_init(a, &c, &d, pressed, 0, log_event, NULL));
}
int main(void)
{
    demo_app a;
    init(&a, false);
    demo_tick(&a, true, 0);
    demo_tick(&a, false, 10);
    demo_tick(&a, true, 20);
    demo_tick(&a, true, 49);
    assert(writes == 0 && a.controller.state == PT_DISARMED);
    demo_tick(&a, true, 50);
    assert(writes == 1 && a.controller.state == PT_HOMING);
    demo_tick(&a, true, 100);
    assert(a.controller.state == PT_READY && accepts == 0); /* Long hold does not turn. */
    demo_tick(&a, false, 110);
    demo_tick(&a, false, 140);
    demo_tick(&a, true, 150);
    demo_tick(&a, true, 180);
    assert(accepts == 0);
    demo_tick(&a, false, 190);
    demo_tick(&a, false, 220);
    assert(accepts == 1 && a.controller.last_id == 1);
    demo_tick(&a, true, 230);
    demo_tick(&a, true, 260);
    assert(busy == 1 && accepts == 1 && a.controller.last_id == 1);
    for (uint32_t now = 261; now <= 600; now++) demo_tick(&a, true, now);
    assert(a.controller.state == PT_READY && accepts == 1); /* No queued/repeating turn. */
    assert(stops == 0);
    demo_tick(&a, false, 610); demo_tick(&a, false, 640);
    demo_tick(&a, true, 650); demo_tick(&a, true, 680);
    demo_tick(&a, true, 1880);
    assert(stops == 1 && accepts == 1 && a.controller.state == PT_DISARMED);
    assert(!demo_led(&a.controller, 0));
    a.controller.state = PT_READY;
    assert(demo_led(&a.controller, 0) && !demo_led(&a.controller, 100));
    pt_link_fault(&a.controller);
    assert(demo_led(&a.controller, 220) && !demo_led(&a.controller, 400));

    init(&a, true); /* Button held at boot: must release before arming. */
    demo_tick(&a, true, 500);
    assert(writes == 0);
    demo_tick(&a, false, 510);
    demo_tick(&a, false, 540);
    demo_tick(&a, true, 550);
    demo_tick(&a, true, 580);
    assert(writes == 1 && a.controller.state == PT_HOMING);
    puts("PASS: button debounce, explicit arm, held-at-boot, busy rejection, no repeats");
    return 0;
}
