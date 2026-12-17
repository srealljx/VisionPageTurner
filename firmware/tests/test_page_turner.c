#include "page_turner.h"
#include <assert.h>
#include <stdio.h>

typedef struct {
    unsigned writes, stops;
    uint16_t pulse;
    bool fail_write;
} fake_servo;

static bool write_pulse(void *context, uint16_t pulse)
{
    fake_servo *servo = context;
    servo->writes++;
    if (servo->fail_write) return false;
    assert(pulse >= 1000 && pulse <= 2000);
    servo->pulse = pulse;
    return true;
}

static void stop(void *context) { ((fake_servo *)context)->stops++; }

/* Computer-only fixtures. Not approved mechanical settings. */
static pt_config config(void)
{
    pt_config c = {1000, 2000, 1500, 1700, 100, 20, 50, 40, 50, 1000, 0, 0, 0, PT_LINEAR};
    return c;
}

static void setup(pt_controller *p, fake_servo *servo, uint32_t start)
{
    pt_config c = config();
    pt_driver d = {write_pulse, stop, servo};
    assert(pt_init(p, &c, &d));
    assert(servo->writes == 0); /* Init must never move hardware. */
    assert(pt_request(p, 1, start) == PT_REJECT_NOT_READY);
    assert(pt_arm(p, start));
    assert(servo->pulse == 1500);
    assert(!pt_arm(p, start));
    assert(pt_request(p, 1, start) == PT_REJECT_BUSY);
    pt_tick(p, start + 49);
    assert(p->state == PT_HOMING);
    pt_tick(p, start + 50);
    assert(p->state == PT_READY);
}

static void cycle(pt_controller *p, uint32_t start, bool reverse)
{
    pt_tick(p, start + 19);
    assert(p->pulse_us == 1500);
    pt_tick(p, start + 20);
    assert(p->pulse_us == (reverse ? 1400 : 1600));
    pt_tick(p, start + 40);
    assert(p->pulse_us == (reverse ? 1300 : 1700));
    assert(p->state == PT_HOLDING);
    pt_tick(p, start + 79);
    assert(p->state == PT_HOLDING);
    pt_tick(p, start + 80);
    assert(p->state == PT_RETURNING);
    pt_tick(p, start + 100);
    pt_tick(p, start + 120);
    assert(p->pulse_us == 1500);
    assert(p->state == PT_SETTLING);
    pt_tick(p, start + 169);
    assert(p->state == PT_SETTLING);
    pt_tick(p, start + 170);
    assert(p->state == PT_READY);
}

static void test_cycle_and_ids(void)
{
    pt_controller p;
    fake_servo servo = {0};
    setup(&p, &servo, 0);
    assert(pt_request(&p, 0, 50) == PT_REJECT_ID);
    assert(pt_request(&p, 10, 50) == PT_ACCEPTED);
    unsigned writes = servo.writes;
    assert(pt_request(&p, 10, 50) == PT_DUPLICATE_ACTIVE);
    assert(servo.writes == writes);
    assert(pt_request(&p, 11, 50) == PT_REJECT_BUSY);
    cycle(&p, 50, false);
    writes = servo.writes;
    assert(pt_request(&p, 10, 220) == PT_DUPLICATE_DONE);
    assert(servo.writes == writes);
    assert(pt_request(&p, 9, 220) == PT_REJECT_ID);
    assert(pt_request(&p, 11, 220) == PT_ACCEPTED); /* Busy did not consume ID. */
    cycle(&p, 220, false);
    assert(pt_request(&p, 10, 390) == PT_REJECT_ID);
    assert(servo.stops == 0);
}

static void test_reverse_and_wrap(void)
{
    pt_controller p;
    fake_servo servo = {0};
    uint32_t start = UINT32_MAX - 80;
    setup(&p, &servo, start);
    p.config.turn_us = 1300;
    assert(pt_request(&p, 1, start + 50) == PT_ACCEPTED);
    cycle(&p, start + 50, true);
}

static void test_nondivisible_steps(void)
{
    pt_controller p;
    fake_servo servo = {0};
    setup(&p, &servo, 0);
    p.config.turn_us = 1650;
    p.config.step_us = 120;
    assert(pt_request(&p, 1, 50) == PT_ACCEPTED);
    pt_tick(&p, 70);
    assert(p.pulse_us == 1620);
    pt_tick(&p, 90);
    assert(p.pulse_us == 1650); /* Clamp final step, do not overshoot. */
    pt_tick(&p, 130);
    pt_tick(&p, 150);
    assert(p.pulse_us == 1530);
    pt_tick(&p, 170);
    assert(p.pulse_us == 1500);
    pt_tick(&p, 220);
    assert(p.state == PT_READY);
}

static void test_stall_and_timeout(void)
{
    pt_controller p;
    fake_servo servo = {0};
    setup(&p, &servo, 0);
    assert(pt_request(&p, 1, 50) == PT_ACCEPTED);
    pt_tick(&p, 500); /* One step only, no catch-up jump after a stalled loop. */
    assert(p.state == PT_OUTBOUND && p.pulse_us == 1600);
    pt_tick(&p, 1050);
    assert(p.state == PT_FAULT && p.error == PT_ERROR_TIMEOUT);
    assert(servo.stops == 1);
    unsigned writes = servo.writes;
    pt_tick(&p, 2000);
    assert(servo.writes == writes && servo.stops == 1);
    assert(pt_request(&p, 1, 2000) == PT_DUPLICATE_FAILED);
    assert(pt_request(&p, 2, 2000) == PT_REJECT_NOT_READY);
    assert(!pt_arm(&p, 2000)); /* Fault never automatically re-arms. */
}

static void test_driver_failure(void)
{
    pt_controller p;
    fake_servo servo = {0};
    setup(&p, &servo, 0);
    assert(pt_request(&p, 1, 50) == PT_ACCEPTED);
    servo.fail_write = true;
    pt_tick(&p, 70);
    assert(p.state == PT_FAULT && p.error == PT_ERROR_DRIVER);
    assert(p.pulse_us == 1500 && servo.stops == 1);
    assert(pt_request(&p, 1, 70) == PT_DUPLICATE_FAILED);

    pt_config c = config();
    pt_driver d = {write_pulse, stop, &servo};
    assert(pt_init(&p, &c, &d));
    assert(!pt_arm(&p, 100));
    assert(p.state == PT_FAULT && servo.stops == 2);
}

static void test_bad_configuration(void)
{
    pt_controller p;
    fake_servo servo = {0};
    pt_config c = config();
    pt_driver d = {write_pulse, stop, &servo};
    c.home_us = 999;
    assert(!pt_init(&p, &c, &d));
    assert(!pt_arm(&p, 0));
    c = config(); c.step_ms = 0;
    assert(!pt_init(&p, &c, &d));
    c = config(); c.timeout_ms = UINT32_MAX;
    assert(!pt_init(&p, &c, &d));
    c = config(); c.turn_us = c.home_us;
    assert(!pt_init(&p, &c, &d));
    c = config(); d.stop_output = NULL;
    assert(!pt_init(&p, &c, &d));
    assert(!pt_init(NULL, &c, &d));
    assert(!pt_init(&p, NULL, &d));
    assert(!pt_init(&p, &c, NULL));
    pt_tick(NULL, 0);
    assert(pt_request(NULL, 1, 0) == PT_REJECT_ID);
    assert(servo.writes == 0 && servo.stops == 0);
}

static void test_homing_timeout(void)
{
    pt_controller p;
    fake_servo servo = {0};
    pt_config c = config();
    pt_driver d = {write_pulse, stop, &servo};
    assert(pt_init(&p, &c, &d));
    assert(pt_arm(&p, 0));
    pt_tick(&p, 1000);
    assert(p.state == PT_FAULT && p.error == PT_ERROR_TIMEOUT);
}

static void test_profiles(void)
{
    assert(pt_duration(&pt_defaults) == 1500);
    for (unsigned mode = 0; mode <= 2; ++mode) {
        for (unsigned reverse = 0; reverse <= 1; ++reverse) {
            fake_servo servo = {0};
            pt_driver d = {write_pulse, stop, &servo};
            pt_controller p;
            assert(pt_init(&p, &pt_defaults, &d));
            pt_config c = pt_defaults;
            c.curve = (pt_curve)mode;
            c.ramp_ms = mode ? 100 : 0;
            c.return_ms = 600;
            c.turn_us = reverse ? 1100 : 1900;
            c.timeout_ms = 1700;
            assert(!pt_apply_config(&p, &c) && p.config.return_ms == 400);
            c.timeout_ms++;
            assert(pt_apply_config(&p, &c) && pt_duration(&c) == 1700);
            assert(pt_arm(&p, 0));
            pt_tick(&p, 500);
            assert(pt_request(&p, 1, 500) == PT_ACCEPTED);
            assert(!pt_apply_config(&p, &pt_defaults));
            for (unsigned t = 1; t <= 1700; ++t) {
                unsigned prev = p.pulse_us;
                pt_tick(&p, t + 500);
                if ((t <= 400) != reverse) assert(p.pulse_us >= prev);
                else assert(p.pulse_us <= prev);
                if (t == 20) {
                    unsigned delta = reverse ? 1500 - p.pulse_us : p.pulse_us - 1500;
                    assert(delta == (mode == 0 ? 20U : mode == 1 ? 3U : 1U));
                }
                if (t == 400) assert(p.pulse_us == c.turn_us && p.state == PT_HOLDING);
                if (t < 1700) assert(p.state != PT_READY);
            }
            assert(p.state == PT_READY && p.pulse_us == c.home_us);
        }
    }
    pt_config c = pt_defaults;
    c.curve = PT_SMOOTH;
    assert(!pt_duration(&c));
    c.ramp_ms = 220;
    assert(!pt_duration(&c));
    c.ramp_ms = 100;
    c.return_ms = 301;
    assert(!pt_duration(&c));
}

int main(void)
{
    test_cycle_and_ids();
    test_reverse_and_wrap();
    test_nondivisible_steps();
    test_stall_and_timeout();
    test_driver_failure();
    test_bad_configuration();
    test_homing_timeout();
    test_profiles();
    pt_controller p;
    fake_servo servo = {0};
    setup(&p, &servo, 0);
    uint32_t now = UINT32_MAX - 10000U;
    for (unsigned i = 1; i <= 100000; i++) {
        assert(pt_request(&p, i, now) == PT_ACCEPTED);
        for (unsigned j = 0; j < 170; j += 10) pt_tick(&p, now += 10);
        assert(p.state == PT_READY && p.stats.completed == i && servo.stops == 0);
    }
    puts("PASS: 9 test groups (timing, duplicate IDs, limits, faults, wrap and init)");
    return 0;
}
