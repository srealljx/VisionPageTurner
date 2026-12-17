#include "config_store.h"

enum { WORDS=32, SLOTS=32, PAGE=16, VERSION=1, MAGIC=0x5352, COMMIT=0x5aa5 };

static uint32_t checksum(const uint16_t *record)
{
    uint32_t crc = UINT32_MAX;
    for (unsigned i=0; i<29; i++) {
        crc ^= record[i];
        for (unsigned j=0; j<16; j++)
            crc = (crc >> 1) ^ ((crc & 1U) ? 0xedb88320U : 0U);
    }
    return ~crc;
}

static void put(uint16_t *p, uint32_t x)
{
    p[0] = (uint16_t)x;
    p[1] = (uint16_t)(x >> 16);
}

static uint32_t get(const uint16_t *p)
{
    return p[0] | ((uint32_t)p[1] << 16);
}

/* Field layout never depends on enum size, compiler padding or ABI. */
static void pack(uint16_t *r, const pt_config *c, uint32_t seq)
{
    r[0] = MAGIC; r[1] = VERSION;
    put(r+2, seq);
    r[4] = c->min_us; r[5] = c->max_us; r[6] = c->home_us; r[7] = c->turn_us;
    r[8] = c->step_us; r[9] = (uint16_t)c->curve;
    put(r+10,c->step_ms); put(r+12,c->home_settle_ms); put(r+14,c->turn_hold_ms);
    put(r+16,c->return_settle_ms); put(r+18,c->timeout_ms); put(r+20,c->outbound_ms);
    put(r+22,c->return_ms); put(r+24,c->ramp_ms);
    r[26] = r[27] = r[28] = 0;
    put(r+29, checksum(r));
    r[31] = COMMIT;
}

static unsigned latest(const config_store *s, pt_config *out, uint32_t *seq)
{
    unsigned best = SLOTS;
    *seq = 0;
    for (unsigned i=0; i<SLOTS; i++) {
        uint16_t r[WORDS];
        for (unsigned j=0; j<WORDS; j++) r[j] = s->read(i*WORDS+j);
        if (r[31]!=COMMIT || r[0]!=MAGIC || r[1]!=VERSION || checksum(r)!=get(r+29))
            continue;
        pt_config c = {r[4],r[5],r[6],r[7],r[8],get(r+10),get(r+12),get(r+14),
                       get(r+16),get(r+18),get(r+20),get(r+22),get(r+24),(pt_curve)r[9]};
        uint32_t n = get(r+2);
        if (!pt_duration(&c) || (best!=SLOTS && (uint32_t)(n-*seq)>=0x80000000U)) continue;
        *out = c;
        *seq = n;
        best = i;
    }
    return best;
}

bool store_load(const config_store *s, pt_config *out)
{
    uint32_t seq;
    *out = pt_defaults;
    return latest(s,out,&seq)!=SLOTS;
}

static bool blank(const config_store *s, unsigned slot)
{
    for (unsigned i=0; i<WORDS; i++)
        if (s->read(slot*WORDS+i) != UINT16_MAX) return false;
    return true;
}

bool store_save(const config_store *s, const pt_config *c)
{
    if (!pt_duration(c)) return false;
    uint32_t seq;
    pt_config previous;
    unsigned last = latest(s,&previous,&seq);
    uint16_t record[WORDS];
    pack(record,c,seq+1U);
    if (last!=SLOTS) {
        bool same = true;
        for (unsigned i=4; i<26; i++)
            if (s->read(last*WORDS+i)!=record[i]) same = false;
        if (same) return true;
    }
    unsigned slot = last==SLOTS ? 0 : (last+1)%SLOTS;
    /* Skip torn records. Reclaim only the page opposite the last valid slot. */
    unsigned limit = (slot/PAGE+1)*PAGE;
    while (slot<limit && !blank(s,slot)) slot++;
    if (slot==limit) {
        unsigned page = last==SLOTS ? 1 : 1-last/PAGE;
        if (!s->erase(page)) return false;
        slot = page*PAGE;
    }
    for (unsigned i=0; i<WORDS; i++) {
        unsigned index = slot*WORDS+i;
        if (!s->program(index,record[i]) || s->read(index)!=record[i]) return false;
    }
    return true;
}
