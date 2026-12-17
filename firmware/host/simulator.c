/* Desktop bridge to the ACTUAL firmware C protocol/core, not a Python model.
   F <hex bytes>: feed; T <milliseconds>: tick; R: reset; X: link fault.
   A dot line terminates each bridge transaction. No STM32 peripheral emulation. */
#include "serial_protocol.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static pt_controller controller;
static serial_protocol link;
static uint32_t now;
/* Host-only observation channel, never passed to the V1 frame reader. */
static void report_motion(void)
{
    static const char *const names[] = {
        "DISARMED", "HOMING", "READY", "OUTBOUND", "HOLDING",
        "RETURNING", "SETTLING", "FAULT"
    };
    const pt_config *c = &controller.config;
    unsigned long total = pt_duration(c);
    printf("@ %s %u %lu %lu %u %u %lu\n", names[controller.state],
           (unsigned)controller.pulse_us, (unsigned long)controller.last_id,
           (unsigned long)(now - controller.operation_at), (unsigned)c->home_us,
           (unsigned)c->turn_us, total);
}

static bool write_pulse(void *context, uint16_t value)
{ (void)context; (void)value; return true; }
static void stop(void *context) { (void)context; }
static bool send_frame(void *context, const char *frame)
{ (void)context; return fputs(frame, stdout) >= 0; }
/* Process-local flash image survives R, never persists across simulator exits. */
#include "config_store.h"
static uint16_t image[1024];
static uint16_t read_word(unsigned i) { return image[i]; }
static bool program(unsigned i, uint16_t x) { image[i] &= x; return true; }
static bool erase(unsigned page) { memset(image+page*512,255,1024); return true; }
static const config_store storage = {read_word,program,erase};
static bool save_config(const pt_config *c) { return store_save(&storage,c); }

static void reset(void)
{
    const pt_driver driver = {write_pulse, stop, NULL};
    now = 0;
    pt_config c;
    bool loaded = store_load(&storage,&c);
    if (!pt_init(&controller, &c, &driver) ||
        !sp_init(&link, &controller, send_frame, NULL)) exit(2);
    link.saved = loaded;
    link.save_config = save_config;
}
int main(void)
{
    memset(image,255,sizeof(image));
    bool monitor = false;
    char line[1024];
    reset();
    puts("."); fflush(stdout);
    while (fgets(line, sizeof(line), stdin)) {
        if (line[0] == 'M') monitor = true;
        else if (line[0] == 'R') reset();
        else if (line[0] == 'X') { pt_link_fault(&controller); sp_tick(&link, now); }
        else if (line[0] == 'T' && line[1] == ' ') {
            unsigned long count = strtoul(line + 2, NULL, 10);
            if (count > 10000) return 3;
            for (unsigned long i = 0; i < count; i++) sp_tick(&link, ++now);
        } else if (line[0] == 'F' && line[1] == ' ') {
            size_t n = strcspn(line + 2, "\r\n");
            for (size_t i = 0; i + 1 < n; i += 2) {
                char pair[3] = {line[2 + i], line[3 + i], 0};
                sp_feed(&link, (uint8_t)strtoul(pair, NULL, 16), now);
            }
            sp_tick(&link, now);
        } else return 4;
        if (monitor) report_motion();
        puts("."); fflush(stdout);
    }
    return 0;
}
