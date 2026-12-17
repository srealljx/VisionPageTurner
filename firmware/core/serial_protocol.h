#ifndef SERIAL_PROTOCOL_H
#define SERIAL_PROTOCOL_H
#include "page_turner.h"
#include <stddef.h>

#define SP_LINE_CAP 96U
#define SP_FRAME_CAP 200U
#define SP_GAP_MS 500U

/* Whole frames only; return false if a bounded transport cannot enqueue one.
   Single main-loop context, no blocking or reentry. */
typedef bool (*sp_send)(void *context, const char *frame);
typedef struct {
    pt_controller *controller;
    sp_send send;
    void *context;
    uint32_t session, last_byte_at, retired, request_floor, lease_at;
    uint32_t reset_flags;
    bool watched, saved;
    bool (*save_config)(const pt_config *c);
    size_t used;
    pt_state reported_state;
    bool dropping, saw_cr, link_failed;
    char line[SP_LINE_CAP];
} serial_protocol;

uint16_t sp_crc16(const char *text, size_t length);
/* ASCII body -> body*CRC16\n. Returned length excludes the terminating NUL. */
size_t sp_encode(const char *body, char *frame, size_t capacity);
bool sp_init(serial_protocol *link, pt_controller *controller, sp_send send, void *context);
void sp_feed(serial_protocol *link, uint8_t byte, uint32_t now_ms);
/* Progress motion, check partial-frame timeout, and emit state/completion events. */
void sp_tick(serial_protocol *link, uint32_t now_ms);
/* UART overrun/parity/framing loss: discard until next LF before accepting frames. */
void sp_receive_lost(serial_protocol *link);

#endif
