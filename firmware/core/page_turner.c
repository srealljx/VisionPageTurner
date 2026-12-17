#include "page_turner.h"
#include <stddef.h>
#include <string.h>

#include "motion_config.h"

const pt_config pt_defaults = {
    1000, 2000, 1500, 1900, 20, 20, 500, 400, 300, 5000,
    400, 400, 0, PT_LINEAR
};

uint32_t pt_duration(const pt_config *c)
{
    return motion_validate(c);
}

bool pt_apply_config(pt_controller *p, const pt_config *c)
{
    if (!p || !p->driver.write_pulse || p->state != PT_DISARMED || !pt_duration(c))
        return false;
    p->config = *c;
    return true;
}

static bool active(pt_state state)
{
    return state == PT_HOMING || state == PT_OUTBOUND ||
        state == PT_HOLDING || state == PT_RETURNING || state == PT_SETTLING;
}

static void fail(pt_controller *p, pt_error error)
{
    p->stats.last_error = error;
    if (error == PT_ERROR_TIMEOUT) p->stats.timeout++;
    p->error = error;
    p->state = PT_FAULT;
    p->driver.stop_output(p->driver.context);
}

static bool output(pt_controller *p, uint16_t pulse)
{
    if (!p->driver.write_pulse(p->driver.context, pulse)) {
        fail(p, PT_ERROR_DRIVER);
        return false;
    }
    p->pulse_us = pulse;
    return true;
}

void pt_link_fault(pt_controller *p)
{
    if (p != NULL && p->driver.stop_output != NULL && p->state != PT_FAULT)
        fail(p, PT_ERROR_LINK);
}

bool pt_init(pt_controller *p, const pt_config *config, const pt_driver *driver)
{
    if (p == NULL) return false;
    memset(p, 0, sizeof(*p));
    p->state = PT_DISARMED;
    if (!pt_duration(config) || driver == NULL ||
        driver->write_pulse == NULL || driver->stop_output == NULL)
        return false;
    p->config = *config;
    p->driver = *driver;
    return true;
}

bool pt_arm(pt_controller *p, uint32_t now)
{
    if (p == NULL || p->state != PT_DISARMED ||
        p->driver.write_pulse == NULL) return false;
    if (!output(p, p->config.home_us)) return false;
    p->state = PT_HOMING;
    p->phase_at = p->operation_at = now;
    return true;
}

pt_result pt_request(pt_controller *p, uint32_t id, uint32_t now)
{
    if (p == NULL || id == 0) return PT_REJECT_ID;
    p->stats.requests++;
    if (p->has_id && id == p->last_id) {
        p->stats.duplicate++;
        if (p->state == PT_FAULT) return PT_DUPLICATE_FAILED;
        if (p->state == PT_READY) return PT_DUPLICATE_DONE;
        return PT_DUPLICATE_ACTIVE;
    }
    if (p->has_id && id < p->last_id) return PT_REJECT_ID;
    if (p->state == PT_DISARMED || p->state == PT_FAULT)
        return PT_REJECT_NOT_READY;
    if (p->state != PT_READY) { p->stats.busy++; return PT_REJECT_BUSY; }
    p->last_id = id;
    p->has_id = true;
    p->motion_step = 0;
    p->state = PT_OUTBOUND;
    p->operation_at = p->step_at = now;
    return PT_ACCEPTED;
}

static bool move_step(pt_controller *p, uint16_t target, uint32_t now)
{
    uint32_t next = p->pulse_us;
    if ((uint32_t)(now - p->step_at) < p->config.step_ms) return false;
    p->step_at = now;
    if (p->config.outbound_ms) {
        bool forward = p->state == PT_OUTBOUND;
        uint32_t length = forward ? p->config.outbound_ms : p->config.return_ms;
        uint32_t elapsed = ++p->motion_step * p->config.step_ms;
        uint16_t from = forward ? p->config.home_us : p->config.turn_us;
        uint32_t distance = from < target ? target - from : from - target;
        uint32_t delta = (distance * motion_fraction(&p->config, elapsed, length) + 5000U) / 10000U;
        next = from < target ? from + delta : from - delta;
        return output(p, (uint16_t)next) && elapsed == length;
    }
    if (next < target) {
        next += p->config.step_us;
        if (next > target) next = target;
    } else if (next > target) {
        uint32_t distance = next - target;
        next = distance <= p->config.step_us ? target : next - p->config.step_us;
    }
    return output(p, (uint16_t)next) && next == target;
}

void pt_tick(pt_controller *p, uint32_t now)
{
    if (p == NULL || !active(p->state)) return;
    if ((uint32_t)(now - p->operation_at) >= p->config.timeout_ms) {
        fail(p, PT_ERROR_TIMEOUT);
        return;
    }
    switch (p->state) {
    case PT_HOMING:
        if ((uint32_t)(now - p->phase_at) >= p->config.home_settle_ms)
            p->state = PT_READY;
        break;
    case PT_OUTBOUND:
        if (move_step(p, p->config.turn_us, now)) {
            p->state = PT_HOLDING;
            p->phase_at = now;
        }
        break;
    case PT_HOLDING:
        if ((uint32_t)(now - p->phase_at) >= p->config.turn_hold_ms) {
            p->motion_step = 0;
            p->state = PT_RETURNING;
            p->step_at = now;
        }
        break;
    case PT_RETURNING:
        if (move_step(p, p->config.home_us, now)) {
            p->state = PT_SETTLING;
            p->phase_at = now;
        }
        break;
    case PT_SETTLING:
        if ((uint32_t)(now - p->phase_at) >= p->config.return_settle_ms) {
            p->stats.completed++;
            p->stats.last_ms = now - p->operation_at;
            p->state = PT_READY;
        }
        break;
    default:
        break;
    }
}
