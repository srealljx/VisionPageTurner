#ifndef PAGE_TURNER_H
#define PAGE_TURNER_H

#include <stdbool.h>
#include <stdint.h>

/* Pure C control logic. No STM32 registers, HAL, serial port or hidden clock. */
typedef enum {
    PT_DISARMED, PT_HOMING, PT_READY, PT_OUTBOUND, PT_HOLDING,
    PT_RETURNING, PT_SETTLING, PT_FAULT
} pt_state;

typedef enum { PT_ERROR_NONE, PT_ERROR_DRIVER, PT_ERROR_TIMEOUT, PT_ERROR_LINK } pt_error;

typedef enum {
    PT_ACCEPTED, PT_DUPLICATE_ACTIVE, PT_DUPLICATE_DONE, PT_DUPLICATE_FAILED,
    PT_REJECT_BUSY, PT_REJECT_NOT_READY, PT_REJECT_ID
} pt_result;

typedef enum { PT_LINEAR, PT_TRAPEZOID, PT_SMOOTH } pt_curve;

typedef struct {
    uint16_t min_us, max_us, home_us, turn_us, step_us;
    uint32_t step_ms, home_settle_ms, turn_hold_ms, return_settle_ms;
    uint32_t timeout_ms;
    /* Both zero selects legacy fixed pulse increments. */
    uint32_t outbound_ms, return_ms, ramp_ms;
    pt_curve curve;
} pt_config;

extern const pt_config pt_defaults;
uint32_t pt_duration(const pt_config *config); /* 0 for invalid input */

typedef struct {
    /* Return true only if the output request was applied successfully.
       This is NOT position feedback. Callbacks must not block or reenter. */
    bool (*write_pulse)(void *context, uint16_t pulse_us);
    /* Stop requesting PWM on fault. This does not disconnect servo power. */
    void (*stop_output)(void *context);
    void *context;
} pt_driver;

typedef struct {
    pt_config config;
    struct {
        uint32_t requests, completed, busy, duplicate, last_ms;
        uint32_t crc, overflow, lost, timeout, tx_failed;
        pt_error last_error;
    } stats;
    pt_driver driver;
    pt_state state;
    pt_error error;
    uint16_t pulse_us; /* Last successfully requested pulse, not measured position. */
    uint32_t phase_at, operation_at, step_at;
    uint32_t motion_step;
    uint32_t last_id;
    bool has_id;
} pt_controller;

bool pt_apply_config(pt_controller *p, const pt_config *config);
/* Init does not move the servo. Failed init leaves a disabled controller.
   Reinitialization is for deliberate recovery, not automatic retry. */
bool pt_init(pt_controller *controller, const pt_config *config,
             const pt_driver *driver);
/* Explicit permission to output home_us and wait for home_settle_ms.
   No automatic movement on init; homing has no physical position feedback. */
bool pt_arm(pt_controller *controller, uint32_t now_ms);
/* IDs are positive and strictly increasing within ONE boot/session.
   Only the most recent accepted ID has a queryable duplicate result;
   older IDs are rejected. Busy rejection does not consume the ID.
   serial_protocol adds session binding; durable deduplication across resets
   is not provided by this in-memory core. */
pt_result pt_request(pt_controller *controller, uint32_t id, uint32_t now_ms);
/* Call regularly from main loop, including while busy. Milliseconds use uint32_t
   modulo subtraction, like HAL_GetTick. Long stalls do not count as movement.
   Clock must be monotonic modulo wrap; call intervals must stay below 2^31 ms. */
void pt_tick(pt_controller *controller, uint32_t now_ms);
/* Latch a transport fault and stop PWM; never automatically recover/replay. */
void pt_link_fault(pt_controller *controller);

#endif
