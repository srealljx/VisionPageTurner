#include "config_store.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static uint16_t memory[1024], snapshot[1024];
static int remaining;
static unsigned writes, erases;
static uint16_t read_word(unsigned i) { assert(i<1024); return memory[i]; }
static bool program(unsigned i, uint16_t x)
{
    assert(read_word(i)==UINT16_MAX);
    if (!remaining--) return false;
    memory[i]=x;
    writes++;
    return true;
}
static bool erase(unsigned page)
{
    assert(page<2);
    if (!remaining--) return false;
    memset(memory+512*page,255,1024);
    erases++;
    return true;
}

int main(void)
{
    config_store s = {read_word,program,erase};
    pt_config c = pt_defaults, loaded;
    memset(memory,255,sizeof(memory));
    assert(!store_load(&s,&loaded) && loaded.turn_us==1900);
    remaining=100000;
    for (unsigned i=0; i<32; i++) {
        c.turn_us = 1600+i;
        assert(store_save(&s,&c));
        assert(store_save(&s,&c));
        assert(writes==32*(i+1));
        assert(store_load(&s,&loaded) && loaded.turn_us==c.turn_us);
    }
    memcpy(snapshot,memory,sizeof(memory));
    c.turn_us = 1800;
    for (int cut=0; cut<=32; cut++) {
        memcpy(memory,snapshot,sizeof(memory));
        remaining=cut;
        assert(!store_save(&s,&c));
        assert(store_load(&s,&loaded) && loaded.turn_us==1631);
    }
    remaining=100000;
    memcpy(memory,snapshot,sizeof(memory));
    assert(store_save(&s,&c));
    assert(store_load(&s,&loaded) && loaded.turn_us==1800);
    memory[7]^=1;
    assert(store_load(&s,&loaded) && loaded.turn_us==1631);
    for (unsigned i=0; i<1024; i++) {
        c.turn_us = 1700+i%100;
        assert(store_save(&s,&c));
        assert(store_load(&s,&loaded) && loaded.turn_us==c.turn_us);
    }
    assert(erases>60);
    puts("PASS: dual-page journal, 33 cuts, corruption, dedup, 1024 saves");
}
