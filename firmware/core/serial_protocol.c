#include "serial_protocol.h"
#include <string.h>

uint16_t sp_crc16(const char *text, size_t length)
{
    uint16_t crc = 0xffffU;
    for (size_t i = 0; i < length; i++) {
        crc ^= (uint16_t)(uint8_t)text[i] << 8;
        for (unsigned bit = 0; bit < 8; bit++)
            crc = (uint16_t)((crc & 0x8000U) ? ((uint32_t)crc << 1) ^ 0x1021U : (uint32_t)crc << 1);
    }
    return crc;
}

size_t sp_encode(const char *body, char *frame, size_t capacity)
{
    static const char hex[] = "0123456789ABCDEF";
    if (body == NULL || frame == NULL) return 0;
    size_t length = 0;
    while (body[length]) {
        if (capacity < 7U || length >= capacity - 7U) return 0;
        length++;
    }
    if (length == 0 || length + 7U > capacity) return 0;
    uint16_t crc = sp_crc16(body, length);
    for (size_t i = 0; i < length; i++) frame[i] = body[i];
    frame[length++] = '*';
    for (int shift = 12; shift >= 0; shift -= 4)
        frame[length++] = hex[(crc >> shift) & 15U];
    frame[length++] = '\n';
    frame[length] = '\0';
    return length;
}

static const char *state_name(pt_state state)
{
    switch (state) {
    case PT_DISARMED: return "DISARMED";
    case PT_HOMING: return "HOMING";
    case PT_READY: return "READY";
    case PT_OUTBOUND: return "OUTBOUND";
    case PT_HOLDING: return "HOLDING";
    case PT_RETURNING: return "RETURNING";
    case PT_SETTLING: return "SETTLING";
    case PT_FAULT: return "FAULT";
    default: return "UNKNOWN";
    }
}

static const char *error_name(pt_error error)
{
    switch (error) {
    case PT_ERROR_NONE: return "NONE";
    case PT_ERROR_DRIVER: return "DRIVER";
    case PT_ERROR_TIMEOUT: return "TIMEOUT";
    case PT_ERROR_LINK: return "LINK";
    default: return "UNKNOWN";
    }
}

static void append(char **cursor, const char *text)
{
    while (*text) *(*cursor)++ = *text++;
}

static void number(char **cursor, uint32_t value)
{
    char digits[10];
    unsigned count = 0;
    do { digits[count++] = (char)('0' + value % 10U); value /= 10U; } while (value);
    while (count) *(*cursor)++ = digits[--count];
}

static bool emit(serial_protocol *s, const char *prefix, uint32_t request)
{
    /* Internal prefixes <= 88 bytes, common suffix <= 90 bytes. */
    char body[190], frame[SP_FRAME_CAP], *out = body;
    pt_controller *p = s->controller;
    append(&out, prefix);
    append(&out, " SID "); number(&out, s->session);
    append(&out, " REQ "); number(&out, request);
    append(&out, " STATE "); append(&out, state_name(p->state));
    append(&out, " LAST "); number(&out, p->has_id ? p->last_id : 0);
    append(&out, " TARGET "); number(&out, p->pulse_us);
    append(&out, " ERROR "); append(&out, error_name(p->error));
    *out = '\0';
    if (sp_encode(body, frame, sizeof(frame)) && s->send(s->context, frame)) return true;
    p->stats.tx_failed++;
    s->link_failed = true;
    pt_link_fault(p);
    return false;
}

bool sp_init(serial_protocol *s, pt_controller *controller, sp_send send, void *context)
{
    if (s == NULL || controller == NULL || send == NULL) return false;
    memset(s, 0, sizeof(*s));
    s->controller = controller;
    s->send = send;
    s->context = context;
    s->reported_state = controller->state;
    return emit(s, "HELLO V1", 0);
}

static bool equal(const char *a, const char *b)
{
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

static bool decimal(const char *text, uint32_t *value)
{
    uint32_t n = 0;
    if (*text == '\0') return false;
    while (*text) {
        if (*text < '0' || *text > '9') return false;
        unsigned digit = (unsigned)(*text++ - '0');
        if (n > (UINT32_MAX - digit) / 10U) return false;
        n = n * 10U + digit;
    }
    *value = n;
    return true;
}

static bool positive(const char *text, uint32_t *value)
{
    return decimal(text, value) && *value != 0;
}

static int hex_digit(char ch)
{
    if (ch >= '0' && ch <= '9') return ch - '0';
    if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
    if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
    return -1;
}

/* Bounded decimal values, at most six uint32 fields per reply. */
static void values(serial_protocol *s, const char *name, const uint32_t *items, unsigned n)
{
    char prefix[90], *out = prefix;
    append(&out, name);
    for (unsigned i = 0; i < n; i++) {
        *out++ = ' ';
        number(&out, items[i]);
    }
    *out = 0;
    (void)emit(s, prefix, 0);
}

static void configuration(serial_protocol *s, char **tokens, bool set, bool reset)
{
    pt_controller *p = s->controller;
    if (set || reset) {
        if (p->state != PT_DISARMED) { (void)emit(s, "ERR NOT_DISARMED", 0); return; }
        pt_config c = pt_defaults;
        if (set) {
            uint32_t v[12];
            for (unsigned i = 0; i < 12; i++) {
                if (!decimal(tokens[i+2], &v[i]) || (i < 4 && v[i] > 2000)) {
                    (void)emit(s, "ERR NUMBER", 0); return;
                }
            }
            if (v[4] == 0 || v[5] == 0 || v[10] > PT_SMOOTH) {
                (void)emit(s, "ERR CONFIG", 0); return;
            }
            c.min_us = v[0]; c.max_us = v[1]; c.home_us = v[2]; c.turn_us = v[3];
            c.outbound_ms = v[4]; c.return_ms = v[5]; c.turn_hold_ms = v[6];
            c.return_settle_ms = v[7]; c.home_settle_ms = v[8]; c.timeout_ms = v[9];
            c.curve = (pt_curve)v[10]; c.ramp_ms = v[11];
        }
        if (!pt_apply_config(p, &c)) { (void)emit(s, "ERR CONFIG", 0); return; }
        (void)emit(s, set ? "OK SETCFG" : "OK DEFAULT", 0);
        return;
    }
    const pt_config *c = &p->config;
    if (equal(tokens[0], "GETCFG")) {
        uint32_t v[] = {c->min_us, c->max_us, c->home_us, c->turn_us, c->outbound_ms, c->return_ms};
        values(s, "OK GETCFG", v, 6);
    } else {
        uint32_t v[] = {c->turn_hold_ms, c->return_settle_ms, c->home_settle_ms,
                        c->timeout_ms, c->curve, c->ramp_ms};
        values(s, "OK TIMING", v, 6);
    }
}

static void execute(serial_protocol *s, uint32_t now)
{
    if (s->used < 6U || s->line[s->used - 5U] != '*') {
        (void)emit(s, "ERR FRAME", 0); return;
    }
    size_t length = s->used - 5U;
    uint16_t expected = 0;
    for (size_t i = length + 1U; i < s->used; i++) {
        int digit = hex_digit(s->line[i]);
        if (digit < 0) { s->controller->stats.crc++; (void)emit(s, "ERR CRC", 0); return; }
        expected = (uint16_t)((expected << 4) | (unsigned)digit);
    }
    if (sp_crc16(s->line, length) != expected) { s->controller->stats.crc++; (void)emit(s, "ERR CRC", 0); return; }
    s->line[length] = '\0';
    char *tokens[14] = {s->line, NULL, NULL};
    unsigned count = 1;
    for (size_t i = 0; i < length; i++) {
        if (s->line[i] == ' ') {
            if (i == 0 || s->line[i - 1] == '\0' || i + 1U == length || count >= 14) {
                (void)emit(s, "ERR FORMAT", 0); return;
            }
            s->line[i] = '\0';
            tokens[count++] = &s->line[i + 1U];
        }
    }
    if (equal(tokens[0], "HELLO")) { (void)emit(s, count == 1 ? "HELLO V1" : "ERR FORMAT", 0); return; }
    if (equal(tokens[0], "INFO")) {
        (void)emit(s, count != 1 ? "ERR FORMAT" :
                   s->save_config ? (s->saved ?
                   "OK INFO 1.1.0 V1 CURVES STATS CONTROL WATCH CONFIG FLASH VALID" :
                   "OK INFO 1.1.0 V1 CURVES STATS CONTROL WATCH CONFIG FLASH DEFAULT") :
                   "OK INFO 1.1.0 V1 CURVES STATS CONTROL WATCH CONFIG", 0);
        return;
    }
    if (equal(tokens[0], "RESETINFO")) {
        if (count == 1) values(s, "OK RESETINFO", &s->reset_flags, 1);
        else (void)emit(s, "ERR FORMAT", 0);
        return;
    }
    bool stats = equal(tokens[0], "STATS"), errors = equal(tokens[0], "ERRORS");
    bool clear = equal(tokens[0], "CLEARSTATS");
    bool open = equal(tokens[0], "OPEN"), arm = equal(tokens[0], "ARM");
    bool turn = equal(tokens[0], "TURN"), status = equal(tokens[0], "STATUS");
    bool set = equal(tokens[0], "SETCFG"), reset = equal(tokens[0], "DEFAULT");
    bool save = equal(tokens[0], "SAVECFG");
    bool cfg = set || reset || equal(tokens[0], "GETCFG") || equal(tokens[0], "TIMING");
    bool disarm = equal(tokens[0], "DISARM"), close = equal(tokens[0], "CLOSE");
    bool stop = equal(tokens[0], "STOP"), recover = equal(tokens[0], "RESETFAULT");
    bool watch = equal(tokens[0], "WATCH");
    if (!open && !arm && !turn && !status && !stats && !errors && !clear &&
        !save && !cfg && !disarm && !close && !stop && !recover && !watch) {
        (void)emit(s, "ERR COMMAND", 0); return;
    }
    if (count != (set ? 14U : turn ? 3U : 2U)) { (void)emit(s, "ERR FORMAT", 0); return; }
    uint32_t session, request = 0;
    if (!positive(tokens[1], &session) || (turn && !positive(tokens[2], &request))) {
        (void)emit(s, "ERR NUMBER", 0); return;
    }
    if (s->link_failed) { (void)emit(s, "ERR LINK_FAULT", request); return; }
    pt_controller *p = s->controller;
    if (open) {
        if (s->session == session) { (void)emit(s, "OK OPEN ALREADY", 0); return; }
        if (s->session != 0) { (void)emit(s, "ERR SESSION_BOUND", 0); return; }
        if (p->state != PT_DISARMED || p->has_id) { (void)emit(s, "ERR NOT_DISARMED", 0); return; }
        if (session == s->retired) { (void)emit(s, "ERR RETIRED", 0); return; }
        s->session = session;
        s->request_floor = 0;
        (void)emit(s, "OK OPEN", 0); return;
    }
    if (s->session == 0) { (void)emit(s, "ERR NEED_OPEN", request); return; }
    if (s->session != session) { (void)emit(s, "ERR SESSION", request); return; }
    s->lease_at = now;
    if (watch) {
        s->watched = true;
        (void)emit(s, "OK WATCH", 0); return;
    }
    if (save) {
        if (!s->save_config) { (void)emit(s,"ERR UNSUPPORTED",0); return; }
        if (p->state!=PT_DISARMED) { (void)emit(s,"ERR NOT_DISARMED",0); return; }
        if (!s->save_config(&p->config)) { (void)emit(s,"ERR STORAGE",0); return; }
        s->saved = true;
        (void)emit(s,"OK SAVECFG",0); return;
    }
    if (cfg) { configuration(s, tokens, set, reset); return; }
    if (stop) {
        pt_link_fault(p);
        (void)emit(s, "OK STOP", 0); return;
    }
    if (disarm || recover) {
        if (recover ? (p->state != PT_FAULT || p->error == PT_ERROR_DRIVER) :
            (p->state != PT_DISARMED && p->state != PT_READY)) {
            (void)emit(s, "ERR STATE", 0); return;
        }
        p->driver.stop_output(p->driver.context);
        if (p->has_id) s->request_floor = p->last_id;
        p->has_id = false;
        p->last_id = 0;
        p->state = PT_DISARMED;
        p->error = PT_ERROR_NONE;
        s->reported_state = PT_DISARMED;
        (void)emit(s, recover ? "OK RESETFAULT" : "OK DISARM", 0); return;
    }
    if (close) {
        if (p->state != PT_DISARMED) { (void)emit(s, "ERR NOT_DISARMED", 0); return; }
        if (emit(s, "OK CLOSE", 0)) {
            s->retired = s->session;
            s->session = 0;
            s->watched = false;
        }
        return;
    }
    if (status) { (void)emit(s, "OK STATUS", 0); return; }
    if (stats) {
        uint32_t data[] = {now, p->stats.requests, p->stats.completed, p->stats.busy,
                           p->stats.duplicate, p->stats.last_ms};
        values(s, "OK STATS", data, 6);
        return;
    }
    if (errors) {
        uint32_t data[] = {p->stats.crc, p->stats.overflow, p->stats.lost,
                           p->stats.timeout, p->stats.tx_failed, p->stats.last_error};
        values(s, "OK ERRORS", data, 6);
        return;
    }
    if (clear) {
        if (p->state != PT_DISARMED && p->state != PT_READY) {
            (void)emit(s, "ERR BUSY", 0); return;
        }
        memset(&p->stats, 0, sizeof(p->stats));
        (void)emit(s, "OK CLEARSTATS", 0);
        return;
    }
    if (arm) {
        if (p->state == PT_FAULT) { (void)emit(s, "ERR FAULT", 0); return; }
        if (p->state != PT_DISARMED) { (void)emit(s, "OK ARM ALREADY", 0); return; }
        bool ok = pt_arm(p, now);
        (void)emit(s, ok ? "OK ARM ACCEPTED" : "ERR FAULT", 0); return;
    }
    if (request <= s->request_floor) { (void)emit(s, "ERR TURN ID", request); return; }
    pt_result result = pt_request(p, request, now);
    const char *reply = "ERR TURN ID";
    switch (result) {
    case PT_ACCEPTED: reply = "OK TURN ACCEPTED"; break;
    case PT_DUPLICATE_ACTIVE: reply = "OK TURN ACTIVE"; break;
    case PT_DUPLICATE_DONE: reply = "OK TURN DONE"; break;
    case PT_DUPLICATE_FAILED: reply = "ERR TURN FAILED"; break;
    case PT_REJECT_BUSY: reply = "ERR TURN BUSY"; break;
    case PT_REJECT_NOT_READY: reply = "ERR TURN NOT_READY"; break;
    case PT_REJECT_ID: break;
    }
    (void)emit(s, reply, request);
}

static void drop(serial_protocol *s, const char *error)
{
    s->used = 0;
    s->saw_cr = false;
    s->dropping = true;
    (void)emit(s, error, 0);
}

void sp_receive_lost(serial_protocol *s) { s->controller->stats.lost++; drop(s, "ERR RX_LOST"); }

void sp_feed(serial_protocol *s, uint8_t byte, uint32_t now)
{
    if ((s->used || s->saw_cr) && (uint32_t)(now - s->last_byte_at) >= SP_GAP_MS)
        drop(s, "ERR GAP_TIMEOUT");
    s->last_byte_at = now;
    if (s->dropping) {
        if (byte == '\n') { s->dropping = false; s->saw_cr = false; }
        return;
    }
    if (byte == '\n') {
        if (s->used) execute(s, now);
        s->used = 0;
        s->saw_cr = false;
        return;
    }
    if (byte == '\r' && !s->saw_cr) { s->saw_cr = true; return; }
    if (s->saw_cr || byte < 32U || byte > 126U) { drop(s, "ERR CHARACTER"); return; }
    if (s->used >= SP_LINE_CAP - 1U) { drop(s, "ERR TOO_LONG"); return; }
    s->line[s->used++] = (char)byte;
}

void sp_tick(serial_protocol *s, uint32_t now)
{
    if ((s->used || s->saw_cr) && (uint32_t)(now - s->last_byte_at) >= SP_GAP_MS)
        drop(s, "ERR GAP_TIMEOUT");
    if (s->watched && (uint32_t)(now - s->lease_at) >= 3000U) {
        s->watched = false;
        pt_link_fault(s->controller);
    }
    pt_tick(s->controller, now);
    pt_state state = s->controller->state;
    if (state != s->reported_state) {
        const char *event = state == PT_FAULT ? "EVT FAULT" : "EVT STATE";
        if (state == PT_READY) event = s->controller->has_id ? "EVT DONE" : "EVT READY";
        if (emit(s, event, s->controller->has_id ? s->controller->last_id : 0))
            s->reported_state = state;
    }
}
