#ifndef CONFIG_STORE_H
#define CONFIG_STORE_H
#include "page_turner.h"

/* Two pages, 16 slots/page, 32 halfwords/slot. Indices relative to the
   reserved area, never absolute addresses in the portable journal. */
typedef struct {
    uint16_t (*read)(unsigned index);
    bool (*program)(unsigned index, uint16_t value);
    bool (*erase)(unsigned page);
} config_store;

bool store_load(const config_store *store, pt_config *out);
bool store_save(const config_store *store, const pt_config *config);
#endif
