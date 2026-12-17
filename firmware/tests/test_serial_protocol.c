#include "serial_protocol.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static serial_protocol link;
static pt_controller controller;
static unsigned writes, stops, messages;
static bool output_fails, tx_fails;
static char last_frame[SP_FRAME_CAP];

static bool write_pulse(void *ctx, uint16_t pulse)
{
    (void)ctx; assert(pulse >= 1000 && pulse <= 2000); writes++;
    return !output_fails;
}
static void stop(void *ctx) { (void)ctx; stops++; }
static bool capture(void *ctx, const char *frame)
{
    (void)ctx;
    if (tx_fails) return false;
    size_t length = strlen(frame);
    assert(length < sizeof(last_frame) && length >= 6);
    assert(frame[length - 1] == '\n' && frame[length - 6] == '*');
    char body[SP_FRAME_CAP], encoded[SP_FRAME_CAP];
    memcpy(body, frame, length - 6); body[length - 6] = '\0';
    assert(sp_encode(body, encoded, sizeof(encoded)) == length);
    assert(strcmp(encoded, frame) == 0);
    strcpy(last_frame, frame); messages++;
    return true;
}
static void expect(const char *prefix) { assert(strncmp(last_frame, prefix, strlen(prefix)) == 0); }
static void raw(const char *frame, uint32_t now)
{
    for (size_t i = 0; frame[i]; i++) sp_feed(&link, (uint8_t)frame[i], now);
}
static void command(const char *body, uint32_t now)
{
    char frame[SP_FRAME_CAP];
    assert(sp_encode(body, frame, sizeof(frame)) > 0);
    raw(frame, now);
}
static void setup(void)
{
    const pt_config c = {1000, 2000, 1500, 1700, 100, 20, 50, 40, 50, 1000, 0, 0, 0, PT_LINEAR};
    const pt_driver d = {write_pulse, stop, NULL};
    writes = stops = messages = 0; output_fails = tx_fails = false;
    assert(pt_init(&controller, &c, &d));
    assert(sp_init(&link, &controller, capture, NULL));
    expect("HELLO V1 SID 0"); assert(writes == 0);
}
static void ready(uint32_t now)
{
    command("OPEN 42", now); expect("OK OPEN SID 42");
    command("ARM 42", now); expect("OK ARM ACCEPTED");
    sp_tick(&link, now + 50); expect("EVT READY");
}
static void complete(uint32_t start)
{
    for (uint32_t elapsed = 1; elapsed <= 170; elapsed++) sp_tick(&link, start + elapsed);
    assert(controller.state == PT_READY); expect("EVT DONE");
}

static void test_crc_and_encoding(void)
{
    assert(sp_crc16("123456789", 9) == 0x29b1U); /* Standard CCITT-FALSE vector. */
    char out[16];
    assert(sp_encode("A", out, 8) == 7);
    assert(sp_encode("A", out, 7) == 0);
    assert(sp_encode("", out, sizeof(out)) == 0);
    assert(sp_encode(NULL, out, sizeof(out)) == 0);
    assert(sp_encode("A", NULL, sizeof(out)) == 0);
}

static void test_session_and_reboot(void)
{
    setup();
    command("ARM 42", 0); expect("ERR NEED_OPEN");
    command("TURN 42 1", 0); expect("ERR NEED_OPEN"); assert(writes == 0);
    command("OPEN 42", 0); expect("OK OPEN SID 42"); assert(writes == 0);
    command("OPEN 42", 0); expect("OK OPEN ALREADY");
    command("OPEN 43", 0); expect("ERR SESSION_BOUND");
    command("ARM 43", 0); expect("ERR SESSION");
    command("STATUS 42", 0); expect("OK STATUS");
    command("HELLO", 0); expect("HELLO V1 SID 42");
    command("ARM 42", 0); expect("OK ARM ACCEPTED");
    unsigned before = writes;
    command("ARM 42", 1); expect("OK ARM ALREADY"); assert(writes == before);
    sp_tick(&link, 50);
    command("TURN 42 1", 50); expect("OK TURN ACCEPTED");
    complete(50);
    setup(); /* Simulate a fresh MCU boot: stale TURN/ARM cannot act directly. */
    command("TURN 42 1", 0); expect("ERR NEED_OPEN");
    command("ARM 42", 0); expect("ERR NEED_OPEN"); assert(writes == 0);
    command("OPEN 99", 0);
    command("ARM 42", 0); expect("ERR SESSION");
    assert(writes == 0);
}

static void test_turns_and_duplicates(void)
{
    setup(); ready(0);
    command("TURN 42 10", 50); expect("OK TURN ACCEPTED");
    command("TURN 42 10", 51); expect("OK TURN ACTIVE");
    command("TURN 42 11", 52); expect("ERR TURN BUSY");
    assert(controller.last_id == 10);
    complete(50);
    unsigned before = writes;
    command("TURN 42 10", 220); expect("OK TURN DONE"); assert(writes == before);
    command("TURN 42 9", 220); expect("ERR TURN ID");
    command("TURN 42 11", 220); expect("OK TURN ACCEPTED");
    complete(220);
    command("TURN 42 10", 390); expect("ERR TURN ID");
}

static void test_partial_crlf_and_stream(void)
{
    setup();
    char frame[SP_FRAME_CAP];
    size_t n = sp_encode("OPEN 42", frame, sizeof(frame));
    for (size_t i = 0; i < n - 1; i++) sp_feed(&link, (uint8_t)frame[i], (uint32_t)i);
    assert(link.session == 0 && writes == 0); /* No terminator, no action. */
    sp_feed(&link, '\r', 20); sp_feed(&link, '\n', 21);
    expect("OK OPEN SID 42");
    command("ARM 42", 22); command("TURN 42 1", 23);
    expect("ERR TURN BUSY"); /* Concatenated frames remain independent. */
    sp_tick(&link, 72); command("TURN 42 1", 72);
    complete(72);
}

static void test_corruption_and_recovery(void)
{
    setup();
    char frame[SP_FRAME_CAP];
    (void)sp_encode("OPEN 42", frame, sizeof(frame));
    frame[5] = '5'; raw(frame, 0); expect("ERR CRC");
    raw("OPEN 42\n", 0); expect("ERR FRAME");
    raw("OPEN 42*GGGG\n", 0); expect("ERR CRC");
    assert(link.session == 0 && writes == 0);
    command("OPEN 42", 0); expect("OK OPEN SID 42");
    sp_feed(&link, 0, 0); expect("ERR CHARACTER");
    command("ARM 42", 0); assert(writes == 0); /* Discard to LF. */
    command("ARM 42", 0); expect("OK ARM ACCEPTED");

    setup();
    for (unsigned i = 0; i < SP_LINE_CAP + 10; i++) sp_feed(&link, 'A', 0);
    expect("ERR TOO_LONG"); assert(link.dropping);
    sp_feed(&link, '\n', 0);
    command("OPEN 42", 0); expect("OK OPEN SID 42");
    assert(writes == 0);
}

static void test_bad_grammar_and_numbers(void)
{
    const char *bad[] = {"OPEN", "OPEN 42 1", " OPEN 42", "OPEN  42", "OPEN 42 ",
        "OPEN 0", "OPEN -1", "OPEN 4294967296", "OPEN +42", "ARM 42 1", "NOPE"};
    setup();
    for (unsigned i = 0; i < sizeof(bad)/sizeof(bad[0]); i++) {
        command(bad[i], 0); expect("ERR ");
        assert(writes == 0 && link.session == 0);
    }
    ready(0);
    command("TURN 42 0", 50); expect("ERR NUMBER");
    command("TURN 42 4294967296", 50); expect("ERR NUMBER");
    command("TURN 42 4294967295", 50); expect("OK TURN ACCEPTED");
    complete(50);
    command("TURN 42 1", 220); expect("ERR TURN ID"); /* No ID wrap reuse. */
}

static void test_timeout_and_rx_loss(void)
{
    setup();
    uint32_t start = UINT32_MAX - 100U;
    raw("ARM", start);
    sp_tick(&link, start + 499U); assert(!link.dropping);
    sp_tick(&link, start + 500U); expect("ERR GAP_TIMEOUT"); assert(link.dropping);
    command("OPEN 42", start + 501U); assert(link.session == 0);
    command("OPEN 42", start + 502U); expect("OK OPEN SID 42");
    sp_receive_lost(&link); expect("ERR RX_LOST");
    command("ARM 42", start + 503U); assert(writes == 0);
    command("ARM 42", start + 504U); expect("OK ARM ACCEPTED");
    sp_tick(&link, start + 554U); assert(controller.state == PT_READY);
}

static void test_faults_and_transport(void)
{
    setup(); ready(0);
    command("TURN 42 1", 50);
    output_fails = true;
    sp_tick(&link, 70); expect("EVT FAULT");
    assert(controller.state == PT_FAULT && stops == 1);
    command("TURN 42 1", 71); expect("ERR TURN FAILED");
    command("ARM 42", 71); expect("ERR FAULT");
    setup(); ready(0); command("TURN 42 1", 50);
    sp_tick(&link, 1050); expect("EVT FAULT");
    assert(controller.error == PT_ERROR_TIMEOUT);
    setup(); ready(0);
    tx_fails = true;
    command("TURN 42 1", 50);
    assert(link.link_failed && controller.state == PT_FAULT && controller.error == PT_ERROR_LINK);
    assert(stops == 1);
    tx_fails = false;
    sp_tick(&link, 51); expect("EVT FAULT");
    command("TURN 42 2", 52); expect("ERR LINK_FAULT");
}

static void test_local_mode_ownership(void)
{
    setup(); assert(pt_arm(&controller, 0));
    command("OPEN 42", 0); expect("ERR NOT_DISARMED");
    assert(link.session == 0);
}

static void test_empty_crlf_and_hello_args(void)
{
    setup();
    unsigned before = messages;
    /* Empty CRLF line must be ignored without ERR CHARACTER. */
    raw("\r\n", 10);
    assert(messages == before);
    command("HELLO", 11); expect("HELLO V1");
    /* HELLO with extra arguments returns ERR FORMAT (not ERR COMMAND). */
    command("HELLO 42", 12); expect("ERR FORMAT");
}

static void test_diagnostics(void)
{
    setup();
    command("INFO", 0); expect("OK INFO 1.1.0 V1 CURVES STATS");
    command("STATS 42", 0); expect("ERR NEED_OPEN");
    ready(0);
    command("TURN 42 1", 50);
    command("TURN 42 1", 51);
    command("TURN 42 2", 52);
    command("CLEARSTATS 42", 53); expect("ERR BUSY");
    complete(53);
    command("STATS 42", 224); expect("OK STATS 224 3 1 1 1 170 SID");
    raw("HELLO*FFFF\n", 225);
    sp_receive_lost(&link); raw("\n", 226);
    command("ERRORS 42", 227); expect("OK ERRORS 1 0 1 0 0 0 SID");
    command("CLEARSTATS 41", 228); expect("ERR SESSION");
    command("CLEARSTATS 42", 229); expect("OK CLEARSTATS");
    command("STATS 42", 230); expect("OK STATS 230 0 0 0 0 0 SID");
    command("TURN 42 1", 231); expect("OK TURN DONE");
}

static void test_control(void)
{
    setup(); ready(0);
    command("WATCH 42", 50); expect("OK WATCH");
    command("TURN 42 1", 60);
    command("CLOSE 42", 61); expect("ERR NOT_DISARMED");
    command("DISARM 42", 62); expect("ERR STATE");
    command("STOP 41", 63); expect("ERR SESSION");
    assert(stops == 0);
    command("STOP 42", 64); expect("OK STOP");
    assert(stops == 1 && controller.state == PT_FAULT);
    command("RESETFAULT 42", 65); expect("OK RESETFAULT");
    command("ARM 42", 66); sp_tick(&link, 116);
    command("TURN 42 1", 117); expect("ERR TURN ID");
    sp_tick(&link, 3116); assert(controller.state == PT_READY);
    sp_tick(&link, 3117); assert(controller.state == PT_FAULT);
    command("RESETFAULT 42", 3118);
    command("CLOSE 42", 3119); expect("OK CLOSE");
    command("OPEN 42", 3120); expect("ERR RETIRED");
    command("OPEN 43", 3121); expect("OK OPEN");
    command("TURN 42 2", 3122); expect("ERR SESSION");
}

int main(void)
{
    test_crc_and_encoding(); test_session_and_reboot(); test_turns_and_duplicates();
    test_partial_crlf_and_stream(); test_corruption_and_recovery();
    test_bad_grammar_and_numbers(); test_timeout_and_rx_loss();
    test_faults_and_transport(); test_local_mode_ownership();
    test_empty_crlf_and_hello_args();
    test_diagnostics();
    test_control();
    puts("PASS: 12 protocol groups (CRC, sessions/reset, duplicates/busy, framing, errors, faults, CRLF/HELLO)");
    return 0;
}
