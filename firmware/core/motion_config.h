#ifndef MOTION_CONFIG_H
#define MOTION_CONFIG_H
#include "page_turner.h"

/* The board envelope is independent of the user's narrower travel limits.
   Durations are bounded to keep all products within unsigned 32-bit. */
static inline uint32_t motion_validate(const pt_config *c)
{
    if (!c || c->min_us < 1000 || c->max_us > 2000 || c->min_us >= c->max_us ||
        c->home_us < c->min_us || c->home_us > c->max_us ||
        c->turn_us < c->min_us || c->turn_us > c->max_us ||
        c->turn_us == c->home_us || !c->step_us || !c->step_ms || c->step_ms > 1000 ||
        !c->home_settle_ms || !c->return_settle_ms || c->turn_hold_ms > 60000 ||
        c->return_settle_ms > 60000 || c->timeout_ms <= c->home_settle_ms ||
        c->timeout_ms > 120000 || (unsigned)c->curve > PT_SMOOTH) return 0;
    uint32_t total = c->turn_hold_ms + c->return_settle_ms;
    if (!c->outbound_ms && !c->return_ms) {
        if (c->curve != PT_LINEAR || c->ramp_ms) return 0;
        uint32_t distance = c->turn_us > c->home_us ?
            c->turn_us - c->home_us : c->home_us - c->turn_us;
        total += 2U * ((distance + c->step_us - 1U) / c->step_us) * c->step_ms;
    } else {
        if (!c->outbound_ms || !c->return_ms || c->outbound_ms > 60000 ||
            c->return_ms > 60000 || c->outbound_ms % c->step_ms ||
            c->return_ms % c->step_ms || c->ramp_ms > c->outbound_ms / 2 ||
            c->ramp_ms > c->return_ms / 2 ||
            (c->curve == PT_LINEAR ? c->ramp_ms != 0 :
             (c->ramp_ms < c->step_ms || c->ramp_ms % c->step_ms))) return 0;
        total += c->outbound_ms + c->return_ms;
    }
    return total < c->timeout_ms ? total : 0;
}

/* Fraction in ten-thousandths. Integrate a linear or smoothstep velocity
   ramp, reflecting the second half to avoid endpoint drift. */
static inline uint32_t motion_fraction(const pt_config *c, uint32_t t, uint32_t length)
{
    if (t >= length) return 10000;
    if (c->curve == PT_LINEAR) return t * 10000U / length;
    bool mirror = t > length / 2;
    if (mirror) t = length - t;
    uint32_t r = c->ramp_ms, area;
    if (t >= r) area = (2U * t - r) * 10000U;
    else {
        uint32_t u = t * 10000U / r;
        uint32_t shape = u;
        if (c->curve == PT_SMOOTH)
            shape = (u * (20000U - u) / 10000U) * u / 10000U;
        area = t * shape;
    }
    uint32_t fraction = area / (2U * (length - r));
    return mirror ? 10000U - fraction : fraction;
}
#endif
